from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pcagent import blockers, claude_rc, config, power
from pcagent.main import create_app

TOKEN = "t" * 32


@pytest.fixture
def client(tmp_path):
    (tmp_path / "proj-a").mkdir()
    (tmp_path / ".hidden").mkdir()
    cfg = config.Config(token=TOKEN, rc_roots=[str(tmp_path)], services=config.DEFAULT_SERVICES)
    return TestClient(create_app(cfg)), tmp_path


def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def test_ping_needs_no_token(client):
    c, _ = client
    r = c.get("/api/v1/ping")
    assert r.status_code == 200 and r.json()["ok"]


@pytest.mark.parametrize("path", ["/api/v1/status", "/api/v1/blockers", "/api/v1/rc/folders", "/api/v1/rc/sessions"])
def test_token_required(client, path):
    c, _ = client
    assert c.get(path).status_code == 401
    assert c.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_status_shape(client):
    c, _ = client
    j = c.get("/api/v1/status", headers=auth()).json()
    assert j["uptime_seconds"] > 0
    assert {s["name"] for s in j["services"]} == {"ComfyUI", "Kobold", "Lumiverse"}
    assert set(j["temps"]) == {"cpu_c", "gpu_c", "nvme_c"}
    assert isinstance(j["gpus"], list) and isinstance(j["drives"], list)


def test_power_requires_confirm(client, monkeypatch):
    c, _ = client
    called = []
    monkeypatch.setattr(power.subprocess, "Popen", lambda *a, **k: called.append(a))
    r = c.post("/api/v1/power", headers=auth(), json={"action": "reboot"}).json()
    assert not r["ok"] and not called
    r = c.post("/api/v1/power", headers=auth(), json={"action": "reboot", "confirm": True}).json()
    assert r["ok"] and called and "reboot" in called[0][0][2]


def test_power_disabled():
    assert not power.power("reboot", True, allowed=False)["ok"]


def test_display_rejects_bad_state(client):
    c, _ = client
    assert c.post("/api/v1/display", headers=auth(), json={"state": "dim"}).status_code == 422


def test_rc_folders_and_allowlist(client):
    c, root = client
    folders = c.get("/api/v1/rc/folders", headers=auth()).json()["folders"]
    assert [f["name"] for f in folders] == ["proj-a"]
    r = c.post("/api/v1/rc/start", headers=auth(), json={"folder": "/etc"}).json()
    assert not r["ok"] and "allowed" in r["message"]
    r = c.post("/api/v1/rc/start", headers=auth(), json={"folder": str(root / "proj-a" / "..")}).json()
    assert not r["ok"]


def test_rc_stop_rejects_odd_names():
    assert not claude_rc.stop_session("; rm -rf ~")["ok"]
    assert not claude_rc.stop_session("other-session")["ok"]


def test_url_regex():
    text = "Connect at https://claude.ai/code/session_01ABC?x=1 │ press space"
    assert claude_rc.URL_RE.findall(text) == ["https://claude.ai/code/session_01ABC?x=1"]


def test_logind_parsing():
    rows = [
        ["handle-power-key:handle-suspend-key", "PowerDevil", "KDE handles power events", "block", 1000, 1],
        ["sleep", "NetworkManager", "NetworkManager needs to turn off networks", "delay", 0, 1],
        ["idle", "firefox", "audio-playing", "block", 1000, 1],
    ]
    items = blockers.parse_logind(rows)
    assert [i["blocks_screen_off"] for i in items] == [False, False, True]
    assert items[0]["harmless"] and items[1]["harmless"]
    blocked, msg = blockers.summarize(items, None)
    assert blocked and msg == "firefox (audio-playing) is keeping the screen on."


def test_kde_parsing_respects_flags():
    rows = [
        ["screen", "Firefox", "Playing video", "block", 0x3],  # active + allowed
        ["screen", "Steam", "Game running", "block", 0x1],  # active but user-blocked
        ["screen", "Old", "gone", "block", 0x2],  # not active
    ]
    items = blockers.parse_kde(rows, structured=True)
    assert [(i["who"], i["blocks_screen_off"]) for i in items] == [("Firefox", True), ("Steam", False)]


def test_nothing_blocking():
    blocked, msg = blockers.summarize([], False)
    assert not blocked and "Nothing is blocking" in msg


def test_config_load(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        (Path(__file__).parents[1] / "config.example.toml")
        .read_text()
        .replace("CHANGE-ME-to-a-long-random-string", "x" * 40)
    )
    cfg = config.load(p)
    assert cfg.port == 8765 and cfg.bind == "tailscale" and len(cfg.services) == 3
    assert cfg.rc_roots and cfg.rc_roots[0].endswith("Projects")  # not swallowed by [[services]]
    p.write_text('token = "short"')
    with pytest.raises(SystemExit):
        config.load(p)
