"""Start and stop apps like ComfyUI, KoboldCpp and Lumiverse.

How the agent knows HOW to start an app, in this order:
  1. config   - a `start = "..."` line in that app's [[services]] block.
  2. learned  - you started it yourself once (any way you like) while the agent was
                running; the agent saw it and remembered the exact command, folder
                and environment (kept in ~/.local/state/pc-agent/apps.json).
  3. found    - a standard install in a usual place (for example ~/ComfyUI with a venv).

Apps the agent starts run as their own systemd user unit (pcapp-<name>), so they keep
running when the agent restarts or updates, and their output goes to the journal:
  journalctl --user -u pcapp-comfyui -n 50
Stop is graceful: SIGTERM first, then a hard kill after `stop_timeout` seconds.

Run `python -m pcagent.apps` (or `pc-agent-apps`) for a plain report of what it found.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import time
from pathlib import Path

import psutil

from .config import Service
from .util import run

UNIT_PREFIX = "pcapp-"
STATE_FILE = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "pc-agent" / "apps.json"
HOME = Path.home()

SHELLS = {"bash", "sh", "zsh", "fish", "dash"}
# Runtimes that often sit between a launch script and the real app (`bun run x`, `uv run x`).
RUNTIMES = {"bun", "node", "npm", "npx", "uv", "python", "python3", "conda", "micromamba"}
# Never treat these as part of an app: terminals, multiplexers, session managers, launchers.
STOP_AT = {
    "systemd",
    "init",
    "konsole",
    "yakuake",
    "kitty",
    "alacritty",
    "foot",
    "wezterm",
    "wezterm-gui",
    "gnome-terminal-server",
    "xterm",
    "ghostty",
    "tmux",
    "tmux: server",
    "screen",
    "sudo",
    "su",
    "sshd",
    "plasmashell",
    "krunner",
    "kwin_wayland",
    "startplasma-wayland",
    "kded6",
    "code",
    "codium",
    "dolphin",
}
# Session-specific variables that shouldn't be copied into a remembered launch.
ENV_SKIP_PREFIXES = (
    "WAYLAND_",
    "DBUS_",
    "XDG_SESSION",
    "XDG_SEAT",
    "XDG_VTNR",
    "SSH_",
    "KONSOLE_",
    "TERM",
    "COLORTERM",
    "SHELL_SESSION",
    "WINDOWID",
    "TMUX",
    "INVOCATION_ID",
    "JOURNAL_STREAM",
    "MANAGERPID",
    "SYSTEMD_EXEC_PID",
    "NOTIFY_SOCKET",
    "MEMORY_PRESSURE_",  # points at the launching service's own cgroup
    "LISTEN_",
    "KDE_SESSION",
    "SESSION_MANAGER",
    "XAUTHORITY",
    "DISPLAY",
    "PWD",
    "OLDPWD",
    "SHLVL",
    "_",
)


# ---------------- finding running apps ----------------


def _name(p: psutil.Process) -> str:
    try:
        return p.name().lower()
    except psutil.Error:
        return ""


def _cmdline(p: psutil.Process) -> list[str]:
    try:
        return p.cmdline()
    except psutil.Error:
        return []


def _base(argv0: str) -> str:
    return os.path.basename(argv0).lstrip("-").lower()


def _is_bare_shell(argv: list[str]) -> bool:
    """An interactive shell (`bash`, `-fish`, `zsh -l`), not one running a script."""
    return bool(argv) and _base(argv[0]) in SHELLS and all(a.startswith("-") and a != "-c" for a in argv[1:])


def _matches(svc: Service, argv: list[str]) -> bool:
    cmd = " ".join(argv).lower()
    return bool(svc.match) and any(m in cmd for m in svc.match)


def _listeners() -> dict[int, int]:
    """port -> pid for TCP ports something of ours is listening on."""
    out: dict[int, int] = {}
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.pid:
                out.setdefault(c.laddr.port, c.pid)
    except (psutil.Error, OSError):
        pass
    return out


def _port_open(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            continue
    return False


class Snapshot:
    """One pass over the process table, shared by every app check."""

    def __init__(self) -> None:
        self.procs: list[tuple[psutil.Process, list[str]]] = []
        for p in psutil.process_iter(["pid", "cmdline"]):
            argv = p.info.get("cmdline") or []
            if argv:
                self.procs.append((p, argv))
        self.listeners = _listeners()

    def hit(self, svc: Service) -> psutil.Process | None:
        """The process that IS the app: the one listening on its port. Only apps without a
        port are found by words in their command line, because words also match things
        like `journalctl -u koboldcpp` or an editor with the app's script open."""
        if svc.port:
            if svc.port in self.listeners:
                try:
                    return psutil.Process(self.listeners[svc.port])
                except psutil.Error:
                    pass
            return None
        if svc.match:
            for p, argv in self.procs:
                if _matches(svc, argv) and p.pid != os.getpid():
                    return p
        return None


def find_root(svc: Service, p: psutil.Process) -> psutil.Process:
    """Walk up from the app's process to the command that launched it (e.g. `bash start.sh`),
    stopping before terminals, interactive shells and other launchers."""
    me = os.getpid()
    root = p
    for _ in range(8):
        try:
            parent = root.parent()
        except psutil.Error:
            break
        if parent is None or parent.pid in (0, 1, me):
            break
        argv = _cmdline(parent)
        name = _name(parent)
        if not argv or name in STOP_AT or _base(argv[0]) in STOP_AT or _is_bare_shell(argv):
            break
        script_shell = _base(argv[0]) in SHELLS  # `bash run.sh` or `sh -c "..."`
        runtime = _base(argv[0]) in RUNTIMES or name in RUNTIMES
        try:
            same_dir = parent.cwd() == root.cwd()
        except psutil.Error:
            same_dir = False
        if script_shell or _matches(svc, argv) or (runtime and same_dir):
            root = parent
            continue
        break
    return root


# ---------------- remembering how an app was started ----------------


def _load_learned() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_learned(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(STATE_FILE)


def _clean_env(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if not k.startswith(ENV_SKIP_PREFIXES)}


def _absolute(prog: str, cwd: str, path: str) -> str:
    """systemd-run looks programs up in the agent's PATH, not the app's (venvs!), so pin the path.
    Symlinks are kept on purpose: venv/bin/python must stay venv/bin/python."""
    if prog.startswith("/"):
        return prog
    if "/" in prog:
        return os.path.normpath(os.path.join(cwd, prog))
    for d in path.split(os.pathsep):
        cand = os.path.join(d, prog)
        if d and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return prog


def learn(svc: Service, root: psutil.Process) -> bool:
    """Remember the command line, folder and environment of a running app. Returns True if new."""
    try:
        argv, cwd = root.cmdline(), root.cwd()
        env = _clean_env(root.environ())
    except psutil.Error:
        return False
    if not argv or root.uids().real != os.getuid():
        return False
    argv = [_absolute(argv[0], cwd, env.get("PATH", "")), *argv[1:]]
    data = _load_learned()
    old = data.get(svc.id, {})
    if old.get("argv") == argv and old.get("cwd") == cwd and old.get("env") == env:
        return False
    data[svc.id] = {"argv": argv, "cwd": cwd, "env": env, "learned_at": int(time.time())}
    _save_learned(data)
    return True


def forget(svc: Service) -> bool:
    data = _load_learned()
    if data.pop(svc.id, None) is None:
        return False
    _save_learned(data)
    return True


# ---------------- finding standard installs ----------------


def _dirs(*names: str) -> list[Path]:
    """Likely install folders: ~/Name, ~/name, and one level deeper (~/AI/Name)."""
    out: list[Path] = []
    for n in names:
        out += [HOME / n, HOME / n.lower()]
        out += sorted(HOME.glob(f"*/{n}")) + sorted(HOME.glob(f"*/{n.lower()}"))
    seen, uniq = set(), []
    for d in out:
        if d not in seen and d.is_dir():
            seen.add(d)
            uniq.append(d)
    return uniq


def _venv_python(d: Path) -> Path | None:
    for v in ("venv", ".venv", "env", "../venv", "../.venv"):
        py = (d / v / "bin" / "python").resolve()
        if py.exists():
            return py
    return None


def _find_comfy(svc: Service) -> dict | None:
    for d in _dirs("ComfyUI"):
        py = _venv_python(d)
        if (d / "main.py").exists() and py:
            argv = [str(py), "main.py"]
            if svc.port and svc.port != 8188:
                argv += ["--port", str(svc.port)]
            return {"argv": argv, "cwd": str(d)}
    return None


def _runs_start_sh(argv: list[str]) -> bool:
    return any(re.search(r"(^|[\s/])start\.sh(\s|$)", a) for a in argv)


def _lumiverse_launch(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """Run Lumiverse's start.sh with its runner, in a pseudo-terminal.

    start.sh only starts the runner when it has a terminal, and without the runner Lumiverse's
    own Update / Restart / Branch buttons fail with "Runner IPC not available". `script` gives
    it a terminal under systemd while the output still goes to the journal. Returns the
    command and extra environment. Without `script`, falls back to plain --no-runner mode."""
    argv = [a for a in argv if a != "--no-runner"]
    argv = [re.sub(r"\s+--no-runner\b", "", a) for a in argv]
    script = shutil.which("script")
    if not script:
        return [*argv, "--no-runner"], {}
    # SHELL: `script -c` runs the command with $SHELL. TERM=dumb: no colour codes in the journal.
    return [script, "-qfec", shlex.join(argv), "/dev/null"], {"SHELL": "/bin/bash", "TERM": "dumb"}


def _find_lumiverse(_svc: Service) -> dict | None:
    for d in _dirs("Lumiverse"):
        if (d / "start.sh").exists() and (d / "package.json").exists():
            argv, env = _lumiverse_launch(["bash", "./start.sh"])
            return {"argv": argv, "cwd": str(d), "env": env}
    return None


def _find_kobold(_svc: Service) -> dict | None:
    """Only when a saved .kcpps settings file says which model to load (otherwise Kobold
    opens its setup window, which nobody can click from a phone)."""
    places = [HOME, HOME / "Downloads", HOME / ".local" / "bin", *_dirs("koboldcpp", "KoboldCpp", "AI", "LLM", "llm")]
    exes: list[Path] = []
    for d in places:
        if d.is_dir():
            exes += [
                f
                for f in sorted(d.glob("koboldcpp*"))
                if f.is_file() and os.access(f, os.X_OK) and f.suffix not in (".kcpps", ".json", ".txt")
            ]
    if not exes:
        return None
    exe = exes[-1]  # sorted, so usually the newest version
    configs = sorted({*exe.parent.glob("*.kcpps"), *HOME.glob("*.kcpps")}, key=lambda f: f.stat().st_mtime)
    if not configs:
        return None
    return {"argv": [str(exe), "--config", str(configs[-1])], "cwd": str(exe.parent)}


FINDERS = {"comfy": _find_comfy, "lumiverse": _find_lumiverse, "kobold": _find_kobold}


def _kind(svc: Service) -> str | None:
    key = (svc.name + " " + " ".join(svc.match)).lower()
    return next((word for word in FINDERS if word in key), None)


def _finder(svc: Service):
    k = _kind(svc)
    return FINDERS[k] if k else None


# ---------------- systemd user services ----------------

UNIT_DIRS = ("~/.config/systemd/user", "/etc/systemd/user", "/usr/lib/systemd/user")
UNIT_GUESSES = {
    "comfy": ["comfyui.service", "comfy.service"],
    "kobold": ["koboldcpp.service", "kobold.service"],
    "lumiverse": ["lumiverse.service"],
}


def _unit_file_exists(unit: str) -> bool:
    return any((Path(d).expanduser() / unit).is_file() for d in UNIT_DIRS)


def own_unit(svc: Service) -> str | None:
    """The user's own systemd service for this app: `unit = ...` in config, or a usual name."""
    if svc.unit:
        return svc.unit if svc.unit.endswith(".service") else f"{svc.unit}.service"
    for u in UNIT_GUESSES.get(_kind(svc) or "", []):
        if _unit_file_exists(u):
            return u
    return None


def unit_name(svc: Service) -> str:
    """The unit the agent itself starts apps in when there's no service of your own."""
    return f"{UNIT_PREFIX}{svc.id}"


def _unit_show(unit: str, *props: str) -> dict[str, str]:
    r = run(["systemctl", "--user", "show", unit, *[f"--property={p}" for p in props]], timeout=5)
    out = {}
    for line in r.stdout.splitlines() if r.ok else []:
        k, _, v = line.partition("=")
        out[k] = v
    return out


def unit_state(unit: str) -> str:
    """active / activating / deactivating / inactive / failed ('' if systemd can't say)."""
    return _unit_show(unit, "ActiveState").get("ActiveState", "")


def unit_active(svc: Service) -> bool:
    return unit_state(f"{unit_name(svc)}.service") in ("active", "activating")


def unit_log(unit: str, lines: int = 15) -> list[str]:
    r = run(["journalctl", "--user", "-u", unit, "-n", str(lines), "-o", "cat", "--no-pager"], timeout=5)
    return [ln for ln in r.stdout.splitlines() if ln.strip()][-lines:] if r.ok else []


def conflicts_of(svc: Service, svcs: list[Service], units: dict[str, str | None]) -> list[Service]:
    """Apps that can't run at the same time as this one: listed in config, or systemd Conflicts=."""
    names = {c.lower() for c in svc.conflicts}
    mine = units.get(svc.id)
    if mine:
        props = _unit_show(mine, "Conflicts", "ConflictedBy")
        conflicting_units = set(" ".join(props.values()).split())
        names |= {o.name.lower() for o in svcs if units.get(o.id) in conflicting_units}
    # Conflicts go both ways, even when only one side wrote them down.
    names |= {o.name.lower() for o in svcs if svc.name.lower() in {c.lower() for c in o.conflicts}}
    return [o for o in svcs if o.id != svc.id and (o.name.lower() in names or o.id in names)]


# ---------------- the start plan ----------------


def _base_path() -> str:
    extra = [str(HOME / p) for p in (".local/bin", ".bun/bin", ".cargo/bin")]
    return os.pathsep.join([*extra, "/usr/local/bin", "/usr/bin", "/bin"])


def plan(svc: Service, learned: dict | None = None, unit: str | None | bool = False) -> dict | None:
    """How this app would be started, or None if the agent doesn't know yet.

    Order: start command in config > your own systemd service > remembered > standard install."""
    if svc.start:
        return {
            "source": "config",
            "argv": ["bash", "-lc", svc.start],
            "cwd": svc.workdir or str(HOME),
            "env": {},
            "shown": svc.start,
        }
    if unit is False:
        unit = own_unit(svc)
    if unit:
        return {"source": "service", "unit": unit, "shown": f"systemctl --user start {unit}", "cwd": str(HOME)}
    rec = (learned if learned is not None else _load_learned()).get(svc.id)
    kind = _kind(svc)
    if rec and kind == "kobold" and len(rec.get("argv") or []) < 2:
        rec = None  # opened Kobold's setup window: that can't be clicked from a phone
    if rec and rec.get("argv"):
        argv = list(rec["argv"])
        env = dict(rec.get("env") or {})
        if kind == "lumiverse" and _runs_start_sh(argv) and _base(argv[0]) != "script":
            argv, extra = _lumiverse_launch(argv)
            env.update(extra)
        return {
            "source": "learned",
            "argv": argv,
            "cwd": rec.get("cwd") or str(HOME),
            "env": env,
            "shown": shlex.join(argv),
        }
    finder = _finder(svc)
    found = finder(svc) if finder else None
    if found:
        return {"source": "found", "env": {}, "shown": shlex.join(found["argv"]), **found}
    return None


def _state(svc: Service, snap: Snapshot, unit: str | None) -> tuple[str, psutil.Process | None, bool]:
    """('running' | 'starting' | 'stopped', the app's process, port open)."""
    hit = snap.hit(svc)
    port_up = bool(svc.port) and (svc.port in snap.listeners or _port_open(svc.port))
    if port_up or (hit is not None and not svc.port):
        return "running", hit, port_up
    for u in filter(None, [unit, f"{unit_name(svc)}.service"]):
        if unit_state(u) in ("active", "activating", "reloading"):
            return "starting", hit, port_up  # service is up but not answering yet (loading a model)
    return ("starting" if hit is not None else "stopped"), hit, port_up


def inspect(svcs: list[Service], snap: Snapshot | None = None, remember: bool = True) -> list[dict]:
    """Running state for each app, plus whether it can be started/stopped. Learns as it goes."""
    snap = snap or Snapshot()
    units = {s.id: own_unit(s) for s in svcs}
    out = []
    for s in svcs:
        state, hit, port_up = _state(s, snap, units[s.id])
        if hit is not None and remember and s.controls and not s.start and not units[s.id]:
            try:
                learn(s, find_root(s, hit))
            except Exception:  # learning is a bonus; never break status for it
                pass
        p = plan(s, unit=units[s.id]) if s.controls else None
        out.append(
            {
                "id": s.id,
                "name": s.name,
                "running": state != "stopped",
                "state": state,
                "pid": hit.pid if hit is not None else None,
                "port": s.port,
                "port_open": port_up,
                "controls": s.controls,
                "can_start": p is not None,
                "start_source": p["source"] if p else None,
                "conflicts": [o.name for o in conflicts_of(s, svcs, units)] if s.controls else [],
            }
        )
    return out


def _get(svcs: list[Service], app_id: str) -> Service | None:
    return next((s for s in svcs if s.id == app_id), None)


def _is_up(svc: Service, unit: str | None = None) -> bool:
    return _state(svc, Snapshot(), unit)[0] != "stopped"


def start(svcs: list[Service], app_id: str, wait: float = 15) -> dict:
    svc = _get(svcs, app_id)
    if not svc or not svc.controls:
        return {"ok": False, "message": "Unknown app."}
    units = {s.id: own_unit(s) for s in svcs}
    unit = units[svc.id]
    if _is_up(svc, unit):
        return {"ok": True, "message": f"{svc.name} is already running."}
    p = plan(svc, unit=unit)
    if not p:
        return {
            "ok": False,
            "message": (
                f"I don't know how to start {svc.name} on this PC yet. Start it once the way you normally do "
                f"and I'll remember, or add a start line for it in the agent settings."
            ),
        }
    if not Path(p["cwd"]).is_dir():
        return {"ok": False, "message": f"{svc.name}'s folder is missing: {p['cwd']}"}

    # Apps that share the graphics card: stop them first so this one has room.
    stopped = []
    for other in conflicts_of(svc, svcs, units):
        if _is_up(other, units[other.id]):
            r = stop(svcs, other.id)
            if not r["ok"]:
                return {
                    "ok": False,
                    "message": f"Couldn't stop {other.name} first, so {svc.name} wasn't started. {r['message']}",
                }
            stopped.append(other.name)
    first = f"Stopped {' and '.join(stopped)} first. " if stopped else ""

    if p["source"] == "service":
        log_unit = p["unit"]
        run(["systemctl", "--user", "reset-failed", log_unit], timeout=5)
        r = run(["systemctl", "--user", "start", "--no-block", log_unit], timeout=30)
    else:
        log_unit = f"{unit_name(svc)}.service"
        run(["systemctl", "--user", "stop", log_unit], timeout=10)  # leftovers from a stuck start
        run(["systemctl", "--user", "reset-failed", log_unit], timeout=5)
        env = {"PATH": _base_path(), **p["env"]}
        r = run(
            [
                "systemd-run",
                "--user",
                f"--unit={unit_name(svc)}",
                "--collect",
                "--quiet",
                f"--description=PC Command Center: {svc.name}",
                f"--working-directory={p['cwd']}",
                "-p",
                f"TimeoutStopSec={svc.stop_timeout}",
                *[f"--setenv={k}={v}" for k, v in env.items() if "\n" not in v and "\n" not in k],
                "--",
                *p["argv"],
            ],
            timeout=15,
        )
    if not r.ok:
        return {"ok": False, "message": f"{first}Couldn't start {svc.name}.", "detail": (r.stderr or r.stdout).strip()}

    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(1)
        if svc.port and _port_open(svc.port):
            return {"ok": True, "message": f"{first}{svc.name} is up.", "source": p["source"]}
        if unit_state(log_unit) in ("failed", "inactive"):
            return {
                "ok": False,
                "message": f"{first}{svc.name} stopped right after starting. The last lines it printed are below.",
                "log": unit_log(log_unit),
                "source": p["source"],
            }
    return {
        "ok": True,
        "message": f"{first}{svc.name} is starting. Loading a model can take a minute or two.",
        "source": p["source"],
    }


def _terminate_tree(root: psutil.Process, extra: list[psutil.Process], timeout: float) -> int:
    me = os.getpid()
    try:
        procs = [root, *root.children(recursive=True), *extra]
    except psutil.Error:
        procs = [root, *extra]
    uid = os.getuid()
    targets, seen = [], set()
    for p in procs:
        try:
            if p.pid in seen or p.pid in (0, 1, me) or p.uids().real != uid:
                continue
        except psutil.Error:
            continue
        seen.add(p.pid)
        targets.append(p)
    for p in targets:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(targets, timeout=timeout)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=5)
    return len(alive)


def stop(svcs: list[Service], app_id: str) -> dict:
    svc = _get(svcs, app_id)
    if not svc or not svc.controls:
        return {"ok": False, "message": "Unknown app."}
    forced = 0
    # systemd sends SIGTERM, then SIGKILL after the service's stop timeout.
    for u in filter(None, [own_unit(svc), f"{unit_name(svc)}.service"]):
        if unit_state(u) in ("active", "activating", "reloading", "deactivating"):
            run(["systemctl", "--user", "stop", u], timeout=svc.stop_timeout + 100)
    if svc.stop:
        run(["bash", "-lc", svc.stop], timeout=svc.stop_timeout + 10)
    hit = Snapshot().hit(svc)
    if hit is not None:  # started some other way (a terminal, a script): stop that process tree
        forced = _terminate_tree(find_root(svc, hit), [hit], timeout=svc.stop_timeout)
    time.sleep(0.5)
    if _is_up(svc, own_unit(svc)):
        return {
            "ok": False,
            "message": f"{svc.name} is still running. It may belong to another user or be restarting itself.",
        }
    if forced:
        return {"ok": True, "message": f"{svc.name} stopped (it had to be forced)."}
    return {"ok": True, "message": f"{svc.name} stopped."}


# ---------------- plain report for the terminal ----------------


def report(svcs: list[Service]) -> str:
    rows = inspect(svcs)
    lines = ["", "Apps the phone page can start and stop:", ""]
    for s, row in zip(svcs, rows, strict=True):
        p = plan(s) if s.controls else None
        lines.append(f"  {s.name} ({row['state'].upper() if row['running'] else 'stopped'}, port {s.port or '-'})")
        if not s.controls:
            lines.append("    Start/Stop buttons are turned off for this one.")
        elif p:
            how = {
                "config": "from your settings",
                "service": "your own systemd service",
                "learned": "remembered from when you last ran it",
                "found": "found a standard install",
            }[p["source"]]
            lines.append(f"    Start button: ready ({how})")
            lines.append(f"    Runs: {p['shown'][:200]}")
            if p["source"] != "service":
                lines.append(f"    In:   {p['cwd']}")
            if row["conflicts"]:
                lines.append(f"    Shares the GPU with {', '.join(row['conflicts'])}: starting it stops them first.")
        elif _kind(s) == "kobold":
            lines.append("    Start button: NOT ready yet. In Kobold's setup window pick your model and")
            lines.append("    settings, click 'Save Config' and save it next to the koboldcpp file, then")
            lines.append("    click Launch. Run this check again after that.")
        else:
            lines.append("    Start button: NOT ready yet. Start it once the way you normally do while")
            lines.append("    the agent is running, then run this check again.")
        lines.append("")
    return "\n".join(lines)


def set_only(text: str, keep: list[str]) -> tuple[str, list[str]]:
    """Mark every [[services]] block not named in `keep` as `hidden = true` (and unhide the rest).
    Works on the file's text so comments and layout stay as they are. Returns (new text, names seen)."""
    want = {k.strip().lower() for k in keep if k.strip()}
    parts = re.split(r"(?m)^(?=\[\[services\]\]\s*$)", text)
    out, seen = [parts[0]], []
    for block in parts[1:]:
        m = re.search(r'(?m)^name\s*=\s*"([^"]*)"', block)
        name = m.group(1) if m else ""
        seen.append(name)
        block = re.sub(r"(?m)^hidden\s*=.*\n?", "", block)
        if m and name.lower() not in want:
            end = m.end()
            block = block[:end] + "\nhidden = true" + block[end:]
        out.append(block)
    return "".join(out), seen


def main(argv: list[str] | None = None) -> None:
    import argparse
    import sys

    from . import config

    ap = argparse.ArgumentParser(prog="pc-agent-apps", description="Show (or choose) the apps on this PC's card.")
    ap.add_argument(
        "--only",
        nargs="+",
        metavar="APP",
        help='show only these apps on the page, e.g. --only ComfyUI ("all" shows every app again)',
    )
    args = ap.parse_args(argv)
    if args.only:
        text = config.DEFAULT_PATH.read_text()
        keep = [] if [a.lower() for a in args.only] == ["all"] else args.only
        new, seen = set_only(text, keep) if keep else (re.sub(r"(?m)^hidden\s*=.*\n?", "", text), [])
        unknown = [k for k in keep if k.lower() not in {n.lower() for n in seen}]
        if unknown:
            sys.exit(f"Not in your settings: {', '.join(unknown)}. Apps listed there: {', '.join(seen) or 'none'}")
        config.DEFAULT_PATH.write_text(new)
        run(["systemctl", "--user", "restart", "pc-agent.service"], timeout=20)
        print("Saved. The phone page will show: " + (", ".join(keep) if keep else "every app") + ".")
    cfg = config.load(config.DEFAULT_PATH)
    print(report(cfg.services))
    if cfg.hidden_services:
        print(f"  Hidden on this PC: {', '.join(cfg.hidden_services)}  (show them again: pc-agent-apps --only all)")
        print()


if __name__ == "__main__":
    main()
