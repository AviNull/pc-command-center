"""Small helpers shared by the agent modules."""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
from dataclasses import dataclass


@dataclass
class CmdResult:
    ok: bool
    code: int
    stdout: str
    stderr: str


def session_env() -> dict[str, str]:
    """Environment for talking to the Plasma (Wayland) desktop session.

    A systemd user service usually inherits WAYLAND_DISPLAY from Plasma, but if
    the agent started before the desktop did, we find the socket ourselves.
    """
    env = dict(os.environ)
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    env["XDG_RUNTIME_DIR"] = runtime
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
    wl = env.get("WAYLAND_DISPLAY")
    if not wl or not os.path.exists(os.path.join(runtime, wl)):
        sockets = sorted(
            p for p in glob.glob(os.path.join(runtime, "wayland-*")) if not p.endswith(".lock")
        )
        if sockets:
            env["WAYLAND_DISPLAY"] = os.path.basename(sockets[0])
        else:  # no desktop session running (e.g. sitting at the login screen)
            env.pop("WAYLAND_DISPLAY", None)
    env.setdefault("QT_QPA_PLATFORM", "wayland")
    return env


def run(cmd: list[str], timeout: float = 10, env: dict[str, str] | None = None) -> CmdResult:
    """Run a command and never raise; the API reports failures as data."""
    if shutil.which(cmd[0]) is None and not os.path.isabs(cmd[0]):
        return CmdResult(False, 127, "", f"'{cmd[0]}' is not installed")
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, env=env or session_env()
        )
        return CmdResult(p.returncode == 0, p.returncode, p.stdout, p.stderr)
    except subprocess.TimeoutExpired:
        return CmdResult(False, 124, "", f"'{cmd[0]}' timed out after {timeout}s")
    except OSError as e:
        return CmdResult(False, 126, "", str(e))


def busctl_json(args: list[str]) -> tuple[object | None, str]:
    """Call busctl with JSON output. Returns (parsed 'data', error message)."""
    r = run(["busctl", "--json=short", *args])
    if not r.ok:
        return None, (r.stderr or r.stdout).strip() or f"busctl exit {r.code}"
    try:
        return json.loads(r.stdout).get("data"), ""
    except (ValueError, AttributeError) as e:
        return None, f"could not parse busctl output: {e}"
