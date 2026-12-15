"""Turn the monitors off/on through KDE (works on Plasma Wayland), report whether
they're on right now, and run a "screens off in N minutes" timer."""

from __future__ import annotations

import re
import threading
import time

from .util import run, session_env

MAX_TIMER_MIN = 240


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


# ---- are the screens on right now? ----
# `kscreen-doctor --dpms show` (Plasma 6.3+) asks KWin for each monitor's real power
# state, so it also sees screens that went dark on their own after the idle timeout.
# Output lines look like:  dpms mode for screen DP-2: off

_DPMS_LINE = re.compile(r"dpms mode for screen\s+(\S+?):\s*(\w+)", re.I)
_OFF_MODES = {"off", "standby", "suspend"}


def parse_dpms(text: str) -> list[dict]:
    screens = []
    for m in _DPMS_LINE.finditer(text):
        mode = m.group(2).lower()
        screens.append({"name": m.group(1), "mode": mode, "on": mode not in _OFF_MODES})
    return screens


def summarize_screens(screens: list[dict]) -> str:
    if not screens:
        return "unknown"
    on = sum(1 for s in screens if s["on"])
    if on == len(screens):
        return "on"
    return "off" if on == 0 else "some"


_cache: dict = {"at": 0.0, "value": None}
_cache_lock = threading.Lock()


def get_screen_state(max_age: float = 3.0) -> dict:
    """{"state": "on"|"off"|"some"|"unknown", "screens": [...], "message": str}"""
    with _cache_lock:
        if _cache["value"] is not None and time.monotonic() - _cache["at"] < max_age:
            return _cache["value"]
    # Old kscreen-doctor versions hang on `show`, so keep the timeout short.
    env = session_env()
    if not env.get("WAYLAND_DISPLAY"):
        value = {
            "state": "unknown",
            "screens": [],
            "message": "Nobody is logged in to the desktop. It may be sitting at the login screen.",
        }
        with _cache_lock:
            _cache.update(at=time.monotonic(), value=value)
        return value
    env["QT_QPA_PLATFORM"] = "wayland"  # never fall back to X11 (crashes without a display)
    r = run(["kscreen-doctor", "--dpms", "show"], timeout=6, env=env)
    screens = parse_dpms(r.stdout + "\n" + r.stderr)
    state = summarize_screens(screens)
    if screens:
        msg = ""
    elif "only supported on wayland" in (r.stdout + r.stderr).lower():
        msg = "Can't tell: the desktop isn't running on Wayland."
    elif r.code == 124:
        msg = "Can't tell: KDE didn't answer (Plasma 6.3 or newer is needed)."
    else:
        msg = "Can't tell right now. Is someone logged in to the desktop?"
    value = {"state": state, "screens": screens, "message": msg}
    with _cache_lock:
        _cache.update(at=time.monotonic(), value=value)
    return value


def forget_screen_state() -> None:
    with _cache_lock:
        _cache["value"] = None


# ---- "screens off in N minutes" timer ----
# Runs inside the agent, so it keeps counting after you close the page.
# Restarting the agent (or the PC) drops it.


class OffTimer:
    def __init__(self, action=None, clock=time.time):
        self._action = action or (lambda: set_displays("off"))
        self._clock = clock
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._due: float | None = None

    def info(self) -> dict:
        with self._lock:
            if self._due is None:
                return {"active": False, "due_at": None, "seconds_left": None}
            left = max(0, int(round(self._due - self._clock())))
            return {"active": True, "due_at": int(self._due), "seconds_left": left}

    def start(self, minutes: float) -> dict:
        if not (0 < minutes <= MAX_TIMER_MIN):
            return {"ok": False, "message": f"Pick between 1 and {MAX_TIMER_MIN} minutes.", **self.info()}
        with self._lock:
            if self._timer:
                self._timer.cancel()
            seconds = minutes * 60
            self._due = self._clock() + seconds
            t = threading.Timer(seconds, self._fire)
            t.daemon = True
            self._timer = t
            t.start()
        label = (
            f"{int(minutes)} minute{'s' if minutes != 1 else ''}" if minutes == int(minutes) else f"{minutes} minutes"
        )
        return {"ok": True, "message": f"Screens will turn off in {label}.", **self.info()}

    def cancel(self) -> dict:
        with self._lock:
            had = self._timer is not None
            if self._timer:
                self._timer.cancel()
            self._timer = None
            self._due = None
        msg = "Timer cancelled." if had else "There was no timer running."
        return {"ok": True, "message": msg, **self.info()}

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
            self._due = None
        self._action()
        forget_screen_state()
