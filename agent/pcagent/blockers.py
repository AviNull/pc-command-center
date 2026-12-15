"""Answer "why won't my screen turn off?".

Two places can hold the screen on:
  * systemd-logind inhibitors (the same list as `systemd-inhibit --list`)
  * KDE PowerDevil inhibitions (apps like browsers or games asking Plasma to
    keep the screen awake, e.g. while a video plays)
"""

from __future__ import annotations

import os
import signal
import time

import psutil

from .util import busctl_json, run

# Things Plasma and the system always hold. They never stop the screen turning off.
_HARMLESS_WHAT = {
    "handle-power-key",
    "handle-suspend-key",
    "handle-hibernate-key",
    "handle-lid-switch",
    "handle-reboot-key",
}

_WHAT_PLAIN = {
    "idle": "keeping the PC from counting as idle (this stops the screen turning off)",
    "sleep": "blocking or delaying sleep",
    "shutdown": "delaying shutdown so it can clean up",
    "handle-power-key": "handling the power button",
    "handle-suspend-key": "handling the sleep key",
    "handle-hibernate-key": "handling the hibernate key",
    "handle-lid-switch": "handling the laptop lid",
    "handle-reboot-key": "handling the reboot key",
}

# PowerDevil RequiredPolicy flags (see powerdevilpolicyagent.h)
_POLICY_INTERRUPT_SESSION = 1
_POLICY_CHANGE_SCREEN = 4
_FLAG_ACTIVE = 0x1
_FLAG_ALLOWED = 0x2

PD_DEST = "org.kde.Solid.PowerManagement"
PD_PATH = "/org/kde/Solid/PowerManagement/PolicyAgent"
PD_IFACE = "org.kde.Solid.PowerManagement.PolicyAgent"


def _proc_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except (psutil.Error, ValueError):
        return ""


def describe_what(what: str) -> str:
    parts = [w for w in what.split(":") if w]
    return "; ".join(_WHAT_PLAIN.get(w, w) for w in parts)


def parse_logind(rows: list) -> list[dict]:
    out = []
    for row in rows:
        what, who, why, mode, uid, pid = row
        kinds = set(what.split(":"))
        blocks_screen = "idle" in kinds and mode == "block"
        harmless = not blocks_screen and (kinds <= _HARMLESS_WHAT or mode == "delay")
        out.append(
            {
                "source": "system",
                "who": who,
                "why": why,
                "what": what,
                "what_plain": describe_what(what),
                "mode": mode,
                "pid": pid,
                "uid": uid,
                "process": _proc_name(pid),
                "blocks_screen_off": blocks_screen,
                "harmless": harmless,
            }
        )
    return out


def parse_kde(rows: list, structured: bool) -> list[dict]:
    out = []
    for row in rows:
        if structured:  # ActiveInhibitions: (what, who, why, mode, flags)
            what, who, why, mode, flags = row
            if not flags & _FLAG_ACTIVE:
                continue
            allowed = bool(flags & _FLAG_ALLOWED)
        else:  # ListInhibitions (older): (who, why)
            who, why = row[0], row[1]
            what, mode, allowed = "", "block", True
        out.append(
            {
                "source": "kde",
                "who": who,
                "why": why,
                "what": what,
                "what_plain": describe_what(what) if what else "asking Plasma to keep the PC awake",
                "mode": mode,
                "allowed": allowed,
                # Plasma ignores an inhibition you've told it to block in the battery/power applet.
                "blocks_screen_off": allowed,
                "harmless": not allowed,
            }
        )
    return out


def _kde_inhibitions() -> tuple[list[dict], str]:
    data, err = busctl_json(["--user", "get-property", PD_DEST, PD_PATH, PD_IFACE, "ActiveInhibitions"])
    if data is not None:
        return parse_kde(data, structured=True), ""
    data, err2 = busctl_json(["--user", "call", PD_DEST, PD_PATH, PD_IFACE, "ListInhibitions"])
    if data is not None:
        return parse_kde(data[0], structured=False), ""
    return [], err2 or err


def _kde_has(policy: int) -> bool | None:
    data, _ = busctl_json(["--user", "call", PD_DEST, PD_PATH, PD_IFACE, "HasInhibition", "u", str(policy)])
    return bool(data[0]) if data else None


def summarize(items: list[dict], kde_screen_flag: bool | None) -> tuple[bool, str]:
    culprits = [i for i in items if i["blocks_screen_off"]]
    blocked = bool(culprits) or bool(kde_screen_flag)
    if culprits:
        names = []
        for c in culprits:
            label = c["who"] or c.get("process") or "Something"
            if c["why"]:
                label += f" ({c['why']})"
            if label not in names:
                names.append(label)
        verb = "is" if len(names) == 1 else "are"
        return True, f"{', '.join(names)} {verb} keeping the screen on."
    if blocked:
        return True, "Plasma says something is keeping the screen on, but it didn't say what."
    return False, (
        "Nothing is blocking it. If the screen still stays on, check that 'Turn off screen' is on in "
        "System Settings > Power Management, or something (a wobbly mouse, a controller) may be sending input."
    )


def get_blockers() -> dict:
    errors = []
    logind_rows, err = busctl_json(
        [
            "--system",
            "call",
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            "ListInhibitors",
        ]
    )
    items = parse_logind(logind_rows[0]) if logind_rows else []
    if err:
        errors.append(f"system list: {err}")
    kde_items, err = _kde_inhibitions()
    if err:
        errors.append(f"KDE list: {err}")
    items += kde_items
    kde_screen = _kde_has(_POLICY_CHANGE_SCREEN)
    blocked, summary = summarize(items, kde_screen)
    if not blocked and len(errors) == 2:
        summary = "Couldn't check: the agent can't reach the system or the KDE desktop right now."
    items.sort(key=lambda i: (not i["blocks_screen_off"], i["harmless"]))
    add_actions(items)
    return {
        "screen_off_blocked": blocked,
        "summary": summary,
        "kde_says_screen_blocked": kde_screen,
        "kde_says_sleep_blocked": _kde_has(_POLICY_INTERRUPT_SESSION),
        "items": items,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# "Kill the blocker": close the app holding the screen on, or pause its video.
#
# The phone only sends back an item's `key`. The agent re-reads the list and
# works out the process again itself, so the page can never name an arbitrary
# process to kill.
# ---------------------------------------------------------------------------

# Parts of the desktop or system. Closing these would break the session.
_PROTECTED = {
    "systemd",
    "init",
    "dbus-daemon",
    "dbus-broker",
    "dbus-broker-launch",
    "sddm",
    "login",
    "plasmashell",
    "kwin_wayland",
    "kwin_wayland_wrapper",
    "kwin_x11",
    "ksmserver",
    "kded5",
    "kded6",
    "startplasma-wayland",
    "startplasma-x11",
    "plasma_session",
    "xwayland",
    "kscreen_backend_launcher",
    "org_kde_powerdevil",
    "powerdevil",
    "polkit-kde-authentication-agent-1",
    "xdg-desktop-portal",
    "xdg-desktop-portal-kde",
    "xdg-desktop-portal-gtk",
    "pipewire",
    "pipewire-pulse",
    "wireplumber",
    "pulseaudio",
    "networkmanager",
    "upowerd",
}
# KDE relays other apps' requests under its own name.
_RELAYS = {
    "org_kde_powerdevil",
    "powerdevil",
    "plasmashell",
    "xdg-desktop-portal",
    "xdg-desktop-portal-kde",
    "ksmserver",
    "kwin_wayland",
}

GRACE_SECONDS = 8


def item_key(item: dict) -> str:
    return "|".join(str(item.get(k) or "") for k in ("source", "who", "why", "pid"))


def _names(p: psutil.Process) -> set[str]:
    out = set()
    try:
        out.add(p.name().lower())
        cmd = p.cmdline()
        if cmd:
            out.add(os.path.basename(cmd[0]).lower())
        exe = p.exe()
        if exe:
            out.add(os.path.basename(exe).lower())
    except (psutil.Error, OSError):
        pass
    out.discard("")
    return out


_INTERPRETERS = ("python", "node", "java", "bash", "sh", "zsh", "fish", "perl", "ruby", "wine", "electron")


def _same_app(a: psutil.Process, b: psutil.Process) -> bool:
    """Same program? (Browser tabs run as copies of the browser's own binary.)"""
    try:
        if a.name() == b.name():
            return True
        exe = a.exe()
        if exe and exe == b.exe():
            return not os.path.basename(exe).lower().startswith(_INTERPRETERS)
    except (psutil.Error, OSError):
        pass
    return False


def _app_root(p: psutil.Process) -> psutil.Process:
    """Climb from a helper process (e.g. a browser tab) to the app's main process."""
    try:
        while True:
            parent = p.parent()
            if parent is None or parent.pid <= 1 or not _same_app(p, parent):
                return p
            p = parent
    except psutil.Error:
        return p


def _candidates(who: str) -> set[str]:
    w = who.strip().lower()
    if not w:
        return set()
    c = {w, w.replace(" ", "-"), w.replace(" ", ""), w.rsplit(".", 1)[-1]}
    c |= {part for part in w.replace(".", " ").split() if len(part) >= 4}
    return {x for x in c if x}


def _find_by_name(who: str) -> list[psutil.Process]:
    want = _candidates(who)
    if not want:
        return []
    uid = os.getuid()
    roots: dict[int, psutil.Process] = {}
    for p in psutil.process_iter():
        try:
            if p.uids().real != uid or not (_names(p) & want):
                continue
        except psutil.Error:
            continue
        r = _app_root(p)
        roots[r.pid] = r
    return list(roots.values())


def _protected(p: psutil.Process) -> bool:
    if p.pid in (os.getpid(), os.getppid()) or p.pid <= 1:
        return True
    try:
        if any(a.pid == p.pid for a in psutil.Process(os.getpid()).parents()):
            return True
    except psutil.Error:
        pass
    return bool(_names(p) & _PROTECTED)


def _label(item: dict, procs: list[psutil.Process]) -> str:
    who = item.get("who") or ""
    if who and "." in who and " " not in who:  # app ids like org.mozilla.firefox
        who = who.rsplit(".", 1)[-1]
    if not who and procs:
        try:
            who = procs[0].name()
        except psutil.Error:
            pass
    return who[:1].upper() + who[1:] if who else "this app"


def resolve(item: dict) -> tuple[list[psutil.Process], str]:
    """Processes that closing this blocker would end, or ([], why we won't)."""
    pid = item.get("pid")
    if pid:
        try:
            p = psutil.Process(int(pid))
            if p.uids().real != os.getuid():
                return [], "This one belongs to the system, not your desktop, so it can't be closed from here."
            names = _names(p)
        except (psutil.Error, ValueError):
            return [], "That program has already gone away. Tap Refresh."
        if names & _RELAYS:
            procs = _find_by_name(item.get("who") or "")
            procs = [q for q in procs if not _protected(q)]
            if procs:
                return procs, ""
            return [], "This is KDE passing on another app's request. Close that app instead."
        root = _app_root(p)
        if _protected(root):
            return [], "This is part of the desktop itself. Closing it would break things, so there's no button."
        return [root], ""
    procs = _find_by_name(item.get("who") or "")
    if not procs:
        return [], "Couldn't match this to a running program, so there's nothing safe to close."
    if any(_protected(q) for q in procs):
        return [], "This is part of the desktop itself. Closing it would break things, so there's no button."
    return procs, ""


# ---- media players (MPRIS): pausing a video usually ends a browser's hold ----


def _dbus(args: list[str]):
    data, _ = busctl_json(["--user", *args])
    return data


def playing_players() -> list[dict]:
    names = _dbus(["call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames"])
    out = []
    for name in names[0] if names else []:
        if not str(name).startswith("org.mpris.MediaPlayer2."):
            continue
        st = _dbus(["get-property", name, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", "PlaybackStatus"])
        if st != "Playing":
            continue
        pid = _dbus(
            [
                "call",
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetConnectionUnixProcessID",
                "s",
                name,
            ]
        )
        chain: set[int] = set()
        if pid:
            try:
                p = psutil.Process(int(pid[0]))
                chain = {p.pid} | {a.pid for a in p.parents()}
            except (psutil.Error, ValueError):
                pass
        out.append({"bus": name, "pids": chain})
    return out


def _players_for(procs: list[psutil.Process], players: list[dict]) -> list[str]:
    pids = {p.pid for p in procs}
    return [pl["bus"] for pl in players if pl["pids"] & pids]


def add_actions(items: list[dict]) -> None:
    players = None
    for item in items:
        item["key"] = item_key(item)
        item.update(can_close=False, can_pause=False, close_label="", close_warning="", close_note="")
        if item.get("harmless"):
            continue
        procs, why = resolve(item)
        if not procs:
            item["close_note"] = why
            continue
        label = _label(item, procs)
        item["can_close"] = True
        item["close_label"] = f"Close {label}"
        item["close_warning"] = (
            f"This closes all of {label}, every window and tab, not just the one playing. "
            "Anything unsaved in it is lost. Browsers usually offer to restore tabs next time."
        )
        if players is None:
            try:
                players = playing_players()
            except Exception:  # never let media lookup break the list
                players = []
        if _players_for(procs, players):
            item["can_pause"] = True


def _close(procs: list[psutil.Process]) -> bool:
    for p in procs:
        try:
            p.send_signal(signal.SIGTERM)
        except psutil.Error:
            pass
    _gone, alive = psutil.wait_procs(procs, timeout=GRACE_SECONDS)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    return not alive


def act(key: str, action: str) -> dict:
    data = get_blockers()
    item = next((i for i in data["items"] if i.get("key") == key), None)
    if item is None:
        return {"ok": False, "message": "That one is already gone. Tap 'Why won't my screen turn off?' again."}
    if action == "pause":
        procs, _ = resolve(item)
        buses = _players_for(procs, playing_players()) if procs else []
        if not buses:
            return {"ok": False, "message": "Nothing from that app is playing right now."}
        for bus in buses:
            run(["busctl", "--user", "call", bus, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", "Pause"])
        return {"ok": True, "message": "Paused. The screen can turn off on its own now."}
    if action != "close":
        return {"ok": False, "message": "Unknown action."}
    if not item.get("can_close"):
        return {"ok": False, "message": item.get("close_note") or "That one can't be closed safely."}
    procs, why = resolve(item)
    if not procs:
        return {"ok": False, "message": why}
    label = item["close_label"].removeprefix("Close ")
    clean = _close(procs)
    time.sleep(0.5)
    msg = f"{label} is closed." if clean else f"{label} didn't close by itself, so it was forced to quit."
    return {"ok": True, "message": msg}
