"""Turn the monitors off/on through KDE (works on Plasma Wayland)."""

from __future__ import annotations

from .util import run


def set_displays(state: str) -> dict:
    if state not in ("on", "off"):
        return {"ok": False, "message": "state must be 'on' or 'off'"}
    r = run(["kscreen-doctor", "--dpms", state], timeout=15)
    if r.ok:
        msg = "Screens are going dark." if state == "off" else "Screens are waking up."
        return {"ok": True, "state": state, "message": msg}
    detail = (r.stderr or r.stdout).strip()
    return {
        "ok": False,
        "state": state,
        "message": "KDE didn't accept the display command. Is someone logged in to the desktop?",
        "detail": detail,
    }
