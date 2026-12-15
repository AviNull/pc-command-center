"""Start/stop Claude Code Remote Control (`claude remote-control`, alias `claude rc`).

Each session runs inside its own tmux session on a private tmux socket, so it
keeps running after the HTTP request ends and you can peek at it from a
terminal with:  tmux -L pcagent attach -t <session>
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import socket
import time
from pathlib import Path

from .util import run

TMUX = ["tmux", "-L", "pcagent"]
PREFIX = "rc-"
URL_RE = re.compile(r"https://claude\.ai/code[^\s'\"<>│]*")
_CLAUDE_CANDIDATES = ("~/.local/bin/claude", "~/.claude/local/claude", "/usr/local/bin/claude", "/usr/bin/claude")


def find_claude(configured: str = "") -> str | None:
    if configured:
        p = Path(configured).expanduser()
        return str(p) if p.exists() else None
    found = shutil.which("claude")
    if found:
        return found
    for c in _CLAUDE_CANDIDATES:
        p = Path(c).expanduser()
        if p.exists():
            return str(p)
    return None


def list_folders(roots: list[str], extra: list[str]) -> list[dict]:
    seen: dict[str, dict] = {}
    for root in roots:
        r = Path(root)
        if not r.is_dir():
            continue
        for child in sorted(r.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir() and not child.name.startswith("."):
                seen[str(child.resolve())] = {"name": child.name, "path": str(child.resolve())}
    for f in extra:
        p = Path(f)
        if p.is_dir():
            seen[str(p.resolve())] = {"name": p.name, "path": str(p.resolve())}
    return list(seen.values())


def _allowed(path: str, roots: list[str], extra: list[str]) -> str | None:
    try:
        target = str(Path(path).expanduser().resolve(strict=True))
    except (OSError, RuntimeError):
        return None
    return target if any(f["path"] == target for f in list_folders(roots, extra)) else None


def _slug(path: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(path).name).strip("-").lower()
    return (s or "folder")[:30]


def _capture(name: str) -> str:
    r = run([*TMUX, "capture-pane", "-p", "-J", "-S", "-200", "-t", name], timeout=5)
    return r.stdout if r.ok else ""


def _session_info(name: str, path: str = "") -> dict:
    text = _capture(name)
    urls = URL_RE.findall(text)
    exited = "[claude exited" in text
    state = "exited" if exited else ("ready" if urls else "starting")
    tail = [ln for ln in text.splitlines() if ln.strip()][-12:]
    return {
        "id": name,
        "folder": path,
        "url": urls[-1] if urls else None,
        "state": state,
        "output_tail": tail,
        "attach_command": f"tmux -L pcagent attach -t {name}",
    }


def list_sessions() -> list[dict]:
    r = run([*TMUX, "list-sessions", "-F", "#{session_name}\t#{session_path}"], timeout=5)
    if not r.ok:
        return []  # no tmux server yet = no sessions
    out = []
    for line in r.stdout.splitlines():
        name, _, path = line.partition("\t")
        if name.startswith(PREFIX):
            out.append(_session_info(name, path))
    return out


def _answer_prompts(name: str, text: str, answered: set[str]) -> None:
    """Say yes to Claude's one-time questions. Only folders you allowlisted get here."""
    checks = {
        "trust": ("Trust " in text and "[y/N]" in text, ["y", "Enter"]),
        "enable": ("Enable Remote Control?" in text, ["y", "Enter"]),
        "spawn": ("Spawn mode for this project" in text, ["1", "Enter"]),
    }
    for key, (seen, keys) in checks.items():
        if seen and key not in answered:
            run([*TMUX, "send-keys", "-t", name, *keys], timeout=5)
            answered.add(key)


def start_session(path: str, roots: list[str], extra: list[str], claude_path: str = "", wait: float = 25) -> dict:
    folder = _allowed(path, roots, extra)
    if not folder:
        return {"ok": False, "message": "That folder isn't on this PC's allowed list."}
    for s in list_sessions():
        if s["folder"] == folder and s["state"] != "exited":
            return {"ok": True, "message": "Already running for that folder.", "session": s}
    if not shutil.which("tmux"):
        return {"ok": False, "message": "tmux isn't installed. Re-run the installer."}
    claude = find_claude(claude_path)
    if not claude:
        return {"ok": False, "message": "Couldn't find the 'claude' command on this PC."}

    name = f"{PREFIX}{_slug(folder)}-{int(time.time()) % 100000}"
    title = f"{socket.gethostname()} · {Path(folder).name}"
    inner = (
        f"{shlex.quote(claude)} remote-control --spawn same-dir --name {shlex.quote(title)}; "
        f'echo "[claude exited with code $?]"; sleep 3600'
    )
    env_path = os.pathsep.join([str(Path(claude).parent), os.environ.get("PATH", "/usr/bin")])
    r = run(
        [
            *TMUX,
            "new-session",
            "-d",
            "-s",
            name,
            "-c",
            folder,
            "-x",
            "220",
            "-y",
            "50",
            "-e",
            f"PATH={env_path}",
            "sh",
            "-c",
            inner,
        ],
        timeout=10,
    )
    if not r.ok:
        return {"ok": False, "message": "Couldn't start the session.", "detail": r.stderr.strip()}

    answered: set[str] = set()
    deadline = time.time() + wait
    info = _session_info(name, folder)
    while time.time() < deadline:
        text = _capture(name)
        _answer_prompts(name, text, answered)
        info = _session_info(name, folder)
        if info["state"] != "starting":
            break
        time.sleep(1)
    ok = info["state"] != "exited"
    msg = {
        "ready": "Remote Control is up. Open the link or find it in the Claude app.",
        "starting": "Still starting. Check the session list in a few seconds.",
        "exited": "Claude stopped right away. See the output for why.",
    }[info["state"]]
    return {"ok": ok, "message": msg, "session": info}


def stop_session(session_id: str) -> dict:
    if not session_id.startswith(PREFIX) or not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        return {"ok": False, "message": "Unknown session."}
    r = run([*TMUX, "kill-session", "-t", session_id], timeout=5)
    if r.ok:
        return {"ok": True, "message": "Session stopped."}
    return {"ok": False, "message": "No such session.", "detail": r.stderr.strip()}
