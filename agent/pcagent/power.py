"""Restart / shut down. The caller must send confirm=true."""

from __future__ import annotations

import subprocess

ACTIONS = {"reboot": "reboot", "shutdown": "poweroff"}


def power(action: str, confirm: bool, allowed: bool, delay: int = 3) -> dict:
    if not allowed:
        return {"ok": False, "message": "Power buttons are turned off in this PC's config."}
    if action not in ACTIONS:
        return {"ok": False, "message": "action must be 'reboot' or 'shutdown'"}
    if confirm is not True:
        return {"ok": False, "message": "Not confirmed. Send confirm=true to really do it."}
    # Wait a moment so this HTTP reply reaches the phone before the PC goes down.
    # --check-inhibitors=no: a stuck app shouldn't stop a shutdown you asked for.
    cmd = f"sleep {int(delay)}; systemctl {ACTIONS[action]} --check-inhibitors=no"
    subprocess.Popen(
        ["sh", "-c", cmd],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    word = "Restarting" if action == "reboot" else "Shutting down"
    return {"ok": True, "action": action, "message": f"{word} in {delay} seconds."}
