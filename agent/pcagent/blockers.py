"""Answer "why won't my screen turn off?".

Two places can hold the screen on:
  * systemd-logind inhibitors (the same list as `systemd-inhibit --list`)
  * KDE PowerDevil inhibitions (apps like browsers or games asking Plasma to
    keep the screen awake, e.g. while a video plays)
"""

from __future__ import annotations

import psutil

from .util import busctl_json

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
        ["--system", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
         "org.freedesktop.login1.Manager", "ListInhibitors"]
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
    return {
        "screen_off_blocked": blocked,
        "summary": summary,
        "kde_says_screen_blocked": kde_screen,
        "kde_says_sleep_blocked": _kde_has(_POLICY_INTERRUPT_SESSION),
        "items": items,
        "errors": errors,
    }
