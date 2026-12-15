import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient
from pcagent import blockers, config, display
from pcagent.main import create_app

TOKEN = "t" * 32
H = {"Authorization": f"Bearer {TOKEN}"}


# ---- screens on/off ----


def test_parse_dpms_real_output():
    out = "dpms mode for screen DP-2: off\ndpms mode for screen DP-1: off\ndpms mode for screen HDMI-A-1: on\n"
    s = display.parse_dpms(out)
    assert [(x["name"], x["on"]) for x in s] == [("DP-2", False), ("DP-1", False), ("HDMI-A-1", True)]
    assert display.summarize_screens(s) == "some"
    assert display.summarize_screens(display.parse_dpms("dpms mode for screen DP-1: on")) == "on"
    assert display.summarize_screens(display.parse_dpms("dpms mode for screen DP-1: standby")) == "off"
    assert display.summarize_screens([]) == "unknown"


def test_screen_state_no_desktop(monkeypatch):
    display.forget_screen_state()
    monkeypatch.setattr(display, "session_env", lambda: {"XDG_RUNTIME_DIR": "/nonexistent"})
    s = display.get_screen_state()
    assert s["state"] == "unknown" and "logged in" in s["message"]
    display.forget_screen_state()


def test_screen_state_unknown_without_kde(monkeypatch):
    display.forget_screen_state()
    monkeypatch.setattr(display, "session_env", lambda: {"WAYLAND_DISPLAY": "wayland-0"})
    monkeypatch.setattr(
        display,
        "run",
        lambda *a, **k: (
            display.run.__class__
            and __import__("pcagent.util", fromlist=["CmdResult"]).CmdResult(False, 124, "", "timed out")
        ),
    )
    s = display.get_screen_state()
    assert s["state"] == "unknown" and "6.3" in s["message"]
    display.forget_screen_state()


@pytest.fixture
def client(monkeypatch):
    display.forget_screen_state()
    monkeypatch.setattr(
        display,
        "get_screen_state",
        lambda max_age=3.0: {"state": "off", "screens": [{"name": "DP-1", "mode": "off", "on": False}], "message": ""},
    )
    app = create_app(config.Config(token=TOKEN, services=config.DEFAULT_SERVICES))
    fired = []
    app.state.off_timer._action = lambda: fired.append(1)
    return TestClient(app), app, fired


def test_status_includes_screens(client):
    c, _, _ = client
    j = c.get("/api/v1/status", headers=H).json()
    assert j["screens"]["state"] == "off" and j["screens"]["timer"]["active"] is False


# ---- timer ----


def test_timer_start_and_cancel(client):
    c, _, fired = client
    r = c.post("/api/v1/display/timer", headers=H, json={"minutes": 10}).json()
    assert r["ok"] and r["active"] and 590 <= r["seconds_left"] <= 600 and "10 minutes" in r["message"]
    assert c.get("/api/v1/display", headers=H).json()["timer"]["active"]
    r = c.post("/api/v1/display/timer", headers=H, json={"cancel": True}).json()
    assert r["ok"] and not r["active"] and not fired


def test_timer_rejects_bad_minutes(client):
    c, _, _ = client
    assert c.post("/api/v1/display/timer", headers=H, json={"minutes": 0}).status_code == 422
    assert c.post("/api/v1/display/timer", headers=H, json={"minutes": 9999}).status_code == 422
    assert not c.post("/api/v1/display/timer", headers=H, json={}).json()["ok"]


def test_timer_fires():
    fired = []
    t = display.OffTimer(action=lambda: fired.append(1))
    t.start(0.01)  # 0.6 s
    time.sleep(1.2)
    assert fired == [1] and not t.info()["active"]


def test_timer_restart_replaces_old_one():
    fired = []
    t = display.OffTimer(action=lambda: fired.append(1))
    t.start(0.01)
    t.start(5)
    time.sleep(1.0)
    assert not fired and t.info()["active"]
    t.cancel()


# ---- kill the blocker ----


@pytest.fixture
def victim(tmp_path):
    # A uniquely named program to stand in for "the app keeping the screen on".
    exe = tmp_path / "screenhog"
    exe.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
    exe.chmod(0o755)
    p = subprocess.Popen([str(exe)])
    time.sleep(0.5)
    yield p
    p.kill()


def _kde_item(who):
    return {
        "source": "kde",
        "who": who,
        "why": "Playing video",
        "what": "idle",
        "mode": "block",
        "pid": None,
        "blocks_screen_off": True,
        "harmless": False,
    }


def test_close_named_app(victim, monkeypatch):
    monkeypatch.setattr(blockers, "playing_players", lambda: [])
    items = [_kde_item("screenhog")]
    blockers.add_actions(items)
    assert items[0]["can_close"] and items[0]["close_label"] == "Close Screenhog"
    monkeypatch.setattr(blockers, "get_blockers", lambda: {"items": items})
    r = blockers.act(items[0]["key"], "close")
    assert r["ok"], r
    assert victim.wait(timeout=5) is not None


def test_unknown_key_does_nothing(monkeypatch):
    monkeypatch.setattr(blockers, "get_blockers", lambda: {"items": []})
    assert not blockers.act("system|x||1", "close")["ok"]


def test_wont_close_system_or_self(monkeypatch):
    monkeypatch.setattr(blockers, "playing_players", lambda: [])
    root_item = {
        "source": "system",
        "who": "ModemManager",
        "why": "",
        "what": "idle",
        "mode": "block",
        "pid": 1,
        "uid": 0,
        "blocks_screen_off": True,
        "harmless": False,
    }
    me = {**root_item, "who": "agent", "pid": os.getpid(), "uid": os.getuid()}
    nothing = _kde_item("no-such-program-zzz")
    items = [root_item, me, nothing]
    blockers.add_actions(items)
    if os.getuid() != 0:
        assert not items[0]["can_close"] and "system" in items[0]["close_note"]
    assert not items[1]["can_close"] and items[1]["close_note"]
    assert not items[2]["can_close"] and "match" in items[2]["close_note"]


def test_harmless_items_get_no_buttons(monkeypatch):
    items = [{**_kde_item("screenhog"), "harmless": True}]
    blockers.add_actions(items)
    assert not items[0]["can_close"] and not items[0]["close_note"]


def test_pause_matches_player_by_process(victim, monkeypatch):
    monkeypatch.setattr(
        blockers, "playing_players", lambda: [{"bus": "org.mpris.MediaPlayer2.screenhog", "pids": {victim.pid, 1}}]
    )
    calls = []
    monkeypatch.setattr(blockers, "run", lambda cmd, **k: calls.append(cmd))
    items = [_kde_item("screenhog")]
    blockers.add_actions(items)
    assert items[0]["can_pause"]
    monkeypatch.setattr(blockers, "get_blockers", lambda: {"items": items})
    assert blockers.act(items[0]["key"], "pause")["ok"]
    assert calls and calls[0][-1] == "Pause" and "org.mpris.MediaPlayer2.screenhog" in calls[0]
    assert victim.poll() is None  # pausing never kills
