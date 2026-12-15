import json

import httpx
import pytest
from app import config
from app.main import create_app
from fastapi.testclient import TestClient

ENV = {
    "PC1_NAME": "Redline",
    "PC1_URL": "http://100.1.1.1:8765",
    "PC1_TOKEN": "tok-red",
    "PC2_NAME": "Vector",
    "PC2_URL": "100.2.2.2:8765",
    "PC2_TOKEN": "tok-vec",
}


class FakeAgents:
    """Pretends to be the PC agents. Redline is up; Vector is unreachable."""

    def __init__(self):
        self.calls = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if req.url.host == "100.2.2.2":
            raise httpx.ConnectError("no route")
        path = req.url.path.removeprefix("/api/v1")
        if path != "/ping" and req.headers.get("authorization") != "Bearer tok-red":
            return httpx.Response(401, json={"detail": "bad or missing token"})
        body = json.loads(req.content) if req.content else None
        if path == "/comfy/image":
            fn = req.url.params["filename"]
            ctype = "image/svg+xml" if fn.endswith(".svg") else "image/png"
            return httpx.Response(200, content=b"IMG", headers={"content-type": ctype})
        match req.method, path:
            case "GET", "/ping":
                return httpx.Response(200, json={"ok": True, "hostname": "redline", "version": "0.1.0"})
            case "GET", "/status":
                return httpx.Response(
                    200,
                    json={
                        "uptime_seconds": 3600,
                        "temps": {"cpu_c": 50},
                        "services": [{"name": "ComfyUI", "running": True}],
                    },
                )
            case "POST", "/display":
                return httpx.Response(
                    200, json={"ok": True, "state": body["state"], "message": "Screens are going dark."}
                )
            case "GET", "/blockers":
                return httpx.Response(
                    200, json={"screen_off_blocked": False, "summary": "Nothing.", "items": [], "errors": []}
                )
            case "POST", "/power":
                return httpx.Response(200, json={"ok": body["confirm"], "message": "Restarting."})
            case "GET", "/rc/folders":
                return httpx.Response(200, json={"folders": [{"name": "app", "path": "/home/j/app"}]})
            case "GET", "/rc/sessions":
                return httpx.Response(200, json={"sessions": []})
            case "POST", "/rc/start":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "message": "Ready.",
                        "session": {"id": "rc-app-1", "url": "https://claude.ai/code/x"},
                    },
                )
            case "GET", "/comfy/workflows":
                return httpx.Response(
                    200,
                    json={
                        "online": True,
                        "folders": ["/home/j/ComfyUI Phone Workflows"],
                        "workflows": [{"name": "Basic", "ok": True}],
                    },
                )
            case "POST", "/comfy/generate":
                if body["workflow"] == "missing":
                    return httpx.Response(400, json={"detail": "No workflow called 'missing'."})
                return httpx.Response(200, json={"ok": True, "prompt_id": "p1", "seed": body.get("seed") or 9})
            case "GET", "/comfy/jobs/p1":
                return httpx.Response(200, json={"state": "done", "images": [{"filename": "a.png"}]})
            case "POST", "/comfy/claude":
                if body["idea"] == "old agent":
                    return httpx.Response(404, json={"detail": "Not Found"})
                return httpx.Response(200, json={"ok": True, "id": "abc123", "message": "Claude is on it."})
            case "GET", "/comfy/claude/abc123":
                return httpx.Response(200, json={"id": "abc123", "state": "working", "step": "Thinking…"})
            case "POST", "/comfy/claude/cancel":
                return httpx.Response(200, json={"ok": True, "message": "Cancelled."})
            case "POST", "/comfy/cancel":
                return httpx.Response(200, json={"ok": True, "message": "Cancelled."})
            case "POST", "/apps/start":
                return httpx.Response(200, json={"ok": True, "message": f"{body['app']} is up."})
            case "POST", "/apps/stop":
                return httpx.Response(200, json={"ok": True, "message": f"{body['app']} stopped."})
            case "POST", "/display/timer":
                if body.get("cancel"):
                    return httpx.Response(200, json={"ok": True, "message": "Timer cancelled.", "active": False})
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "message": "Screens will turn off in 10 minutes.",
                        "active": True,
                        "seconds_left": int(body["minutes"] * 60),
                    },
                )
            case "POST", "/blockers/act":
                return httpx.Response(200, json={"ok": True, "message": f"{body['action']}d {body['key']}"})
            case "POST", "/rc/stop":
                return httpx.Response(200, json={"ok": True, "message": "Stopped."})
        return httpx.Response(404, json={"detail": "Not Found"})


class FakeWol:
    def __init__(self):
        self.calls = []

    def __call__(self, mac, bcast):
        self.calls.append((mac, bcast))
        return ["255.255.255.255"]


WOL_ENV = dict(ENV, PC1_MAC="AA-BB-CC-DD-EE-FF", PC1_WOL_BROADCAST="192.168.0.255")


@pytest.fixture
def setup():
    fake = FakeAgents()
    app = create_app(config.load(ENV), transport=httpx.MockTransport(fake))
    with TestClient(app) as c:
        yield c, fake


def test_config_parsing():
    s = config.load(ENV)
    assert [(p.id, p.url) for p in s.pcs] == [("redline", "http://100.1.1.1:8765"), ("vector", "http://100.2.2.2:8765")]
    assert not s.problems and not s.allow_any
    bad = config.load({"PC1_NAME": "X", "PC1_URL": "http://a"})
    assert not bad.pcs and "PC1_TOKEN" in bad.problems[0]
    assert "No PCs" in config.load({}).problems[0]


def test_pc_list_has_no_tokens(setup):
    c, _ = setup
    r = c.get("/api/pcs")
    assert r.json()["pcs"] == [
        {"id": "redline", "name": "Redline", "can_wake": False},
        {"id": "vector", "name": "Vector", "can_wake": False},
    ]
    assert "tok-" not in r.text


def test_overview_online_and_offline(setup):
    c, _ = setup
    red = c.get("/api/pcs/redline/overview").json()
    assert red["online"] and red["status"]["uptime_seconds"] == 3600
    vec = c.get("/api/pcs/vector/overview").json()
    assert not vec["online"] and "Can't reach Vector" in vec["message"]


def test_token_sent_server_side(setup):
    c, fake = setup
    assert c.post("/api/pcs/redline/display", json={"state": "off"}).json()["ok"]
    assert fake.calls[-1].headers["authorization"] == "Bearer tok-red"


def test_display_validates(setup):
    c, _ = setup
    assert c.post("/api/pcs/redline/display", json={"state": "dim"}).status_code == 422


def test_power_needs_confirm(setup):
    c, fake = setup
    r = c.post("/api/pcs/redline/power", json={"action": "reboot"})
    assert r.status_code == 400 and not fake.calls
    assert c.post("/api/pcs/redline/power", json={"action": "reboot", "confirm": True}).json()["ok"]


def test_rc_flow(setup):
    c, _ = setup
    info = c.get("/api/pcs/redline/rc").json()
    assert info["folders"][0]["name"] == "app"
    r = c.post("/api/pcs/redline/rc/start", json={"folder": "/home/j/app"}).json()
    assert r["session"]["url"].startswith("https://claude.ai/")
    assert c.post("/api/pcs/redline/rc/stop", json={"session": "rc-app-1"}).json()["ok"]


def test_unreachable_action_gives_plain_message(setup):
    c, _ = setup
    r = c.post("/api/pcs/vector/display", json={"state": "on"})
    assert r.status_code == 502 and "Tailscale" in r.json()["message"]


def test_bad_token_message():
    env = dict(ENV, PC1_TOKEN="wrong")
    with TestClient(create_app(config.load(env), transport=httpx.MockTransport(FakeAgents()))) as c:
        r = c.get("/api/pcs/redline/blockers")
        assert r.status_code == 502 and "token" in r.json()["message"]


def test_unknown_pc(setup):
    c, _ = setup
    assert c.get("/api/pcs/nope/blockers").status_code == 404


def test_post_must_be_json(setup):
    c, fake = setup
    r = c.post("/api/pcs/redline/display", data={"state": "off"})
    assert r.status_code == 415 and not fake.calls


def test_page_served(setup):
    c, _ = setup
    assert "PC Command Center" in c.get("/").text
    assert c.get("/static/app.js").status_code == 200


@pytest.mark.parametrize(
    "ip,allowed",
    [
        ("100.101.102.103", True),
        ("127.0.0.1", True),
        ("fd7a:115c:a1e0::1", True),
        ("::ffff:100.64.0.5", True),
        ("192.168.1.20", False),
        ("10.0.0.5", False),
        ("8.8.8.8", False),
        (None, False),
    ],
)
def test_tailscale_only(ip, allowed):
    assert config.client_allowed(ip, allow_any=False) is allowed
    assert config.client_allowed("192.168.1.20", allow_any=True)


def test_lan_client_gets_friendly_page():
    app = create_app(config.load(ENV), transport=httpx.MockTransport(FakeAgents()))
    with TestClient(app, client=("192.168.1.50", 5000)) as c:
        r = c.get("/")
        assert r.status_code == 403 and "Tailscale" in r.text


def test_tailscale_serve_proxy_is_allowed():
    """`tailscale serve` on the same box forwards from 127.0.0.1 (even with a LAN X-Forwarded-For)."""
    app = create_app(config.load(ENV), transport=httpx.MockTransport(FakeAgents()))
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        r = c.get("/api/pcs", headers={"X-Forwarded-For": "192.168.1.50"})
        assert r.status_code == 200


def test_comfy_flow(setup):
    c, fake = setup
    assert c.get("/api/pcs/redline/comfy").json()["workflows"][0]["name"] == "Basic"
    r = c.post("/api/pcs/redline/comfy/generate", json={"workflow": "Basic", "prompt": "fox", "seed": 3}).json()
    assert r["prompt_id"] == "p1" and r["seed"] == 3
    assert json.loads(fake.calls[-1].content)["prompt"] == "fox"
    assert c.get("/api/pcs/redline/comfy/jobs/p1").json()["state"] == "done"
    assert c.post("/api/pcs/redline/comfy/cancel", json={"prompt_id": "p1"}).json()["ok"]


def test_claude_mode_proxy(setup):
    c, fake = setup
    r = c.post("/api/pcs/redline/comfy/claude", json={"idea": "a fox", "workflow": "", "generate": True}).json()
    assert r["id"] == "abc123"
    assert json.loads(fake.calls[-1].content) == {"idea": "a fox", "workflow": "", "generate": True}
    assert c.get("/api/pcs/redline/comfy/claude/abc123").json()["state"] == "working"
    assert c.post("/api/pcs/redline/comfy/claude/cancel", json={"id": "abc123"}).json()["ok"]
    assert c.post("/api/pcs/redline/comfy/claude/cancel", json={"id": "../x"}).status_code == 422
    assert c.post("/api/pcs/redline/comfy/claude", json={"idea": ""}).status_code == 422


def test_claude_mode_old_agent(setup):
    c, _ = setup
    r = c.post("/api/pcs/redline/comfy/claude", json={"idea": "old agent"})
    assert r.status_code == 502 and "out of date" in r.json()["message"]


def test_comfy_errors(setup):
    c, _ = setup
    r = c.post("/api/pcs/redline/comfy/generate", json={"workflow": "missing"})
    assert r.status_code == 400 and "No workflow" in r.json()["message"]
    assert c.post("/api/pcs/redline/comfy/generate", json={"workflow": "x", "width": 99999}).status_code == 422
    assert c.get("/api/pcs/vector/comfy").status_code == 502


def test_comfy_image_passthrough(setup):
    c, fake = setup
    r = c.get("/api/pcs/redline/comfy/image", params={"filename": "a.png", "download": "1"})
    assert r.status_code == 200 and r.content == b"IMG" and r.headers["content-type"] == "image/png"
    assert "attachment" in r.headers["content-disposition"]
    assert fake.calls[-1].headers["authorization"] == "Bearer tok-red"
    assert c.get("/api/pcs/redline/comfy/image", params={"filename": "a.svg"}).status_code == 502


# ---- wake-on-LAN ----


def test_magic_packet():
    from app import wol

    p = wol.magic_packet("aa:bb:cc:dd:ee:ff")
    assert len(p) == 102 and p[:6] == b"\xff" * 6 and p[6:12] == bytes.fromhex("aabbccddeeff")
    assert p[6:] == bytes.fromhex("aabbccddeeff") * 16


@pytest.mark.parametrize(
    "raw,want",
    [
        ("AA-BB-CC-DD-EE-FF", "aa:bb:cc:dd:ee:ff"),
        ("aabbccddeeff", "aa:bb:cc:dd:ee:ff"),
        (" aa:bb:cc:dd:ee:ff ", "aa:bb:cc:dd:ee:ff"),
        ("aa:bb:cc", None),
        ("zz:bb:cc:dd:ee:ff", None),
    ],
)
def test_parse_mac(raw, want):
    assert config.parse_mac(raw) == want


def test_wake_config():
    s = config.load(WOL_ENV)
    assert s.pcs[0].mac == "aa:bb:cc:dd:ee:ff" and s.pcs[0].wol_broadcast == "192.168.0.255"
    assert s.pcs[1].mac is None and not s.problems
    bad = config.load(dict(ENV, PC1_MAC="nope", PC1_WOL_BROADCAST="lan"))
    assert bad.pcs[0].mac is None and bad.pcs[0].wol_broadcast is None and len(bad.problems) == 2


def test_wake_sends_packet_without_agent():
    fake, wol = FakeAgents(), FakeWol()
    app = create_app(config.load(WOL_ENV), transport=httpx.MockTransport(fake), wol_send=wol)
    with TestClient(app) as c:
        pcs = c.get("/api/pcs").json()["pcs"]
        assert [p["can_wake"] for p in pcs] == [True, False]
        r = c.post("/api/pcs/redline/wake", json={})
        assert r.status_code == 200 and r.json()["ok"]
        assert wol.calls == [("aa:bb:cc:dd:ee:ff", "192.168.0.255")]
        assert not fake.calls  # never touches the (sleeping) agent
        r = c.post("/api/pcs/vector/wake", json={})
        assert r.status_code == 400 and "isn't set up" in r.json()["message"]
        assert len(wol.calls) == 1


def test_wake_send_error_is_plain():
    def broken(mac, bcast):
        raise OSError("Network is unreachable")

    app = create_app(config.load(WOL_ENV), transport=httpx.MockTransport(FakeAgents()), wol_send=broken)
    with TestClient(app) as c:
        r = c.post("/api/pcs/redline/wake", json={})
        assert r.status_code == 500 and "unreachable" in r.json()["message"]


def test_wake_real_socket_loopback():
    """The real sender works end to end (sent to the loopback broadcast-ish address)."""
    from app import wol

    assert "127.255.255.255" in wol.send("aa:bb:cc:dd:ee:ff", "127.255.255.255")


def test_app_start_stop(setup):
    c, fake = setup
    r = c.post("/api/pcs/redline/apps/start", json={"app": "comfyui"})
    assert r.status_code == 200 and r.json()["message"] == "comfyui is up."
    r = c.post("/api/pcs/redline/apps/stop", json={"app": "kobold"})
    assert r.json()["ok"] and fake.calls[-1].headers["authorization"] == "Bearer tok-red"
    assert c.post("/api/pcs/redline/apps/start", json={"app": "../x"}).status_code == 422
    r = c.post("/api/pcs/vector/apps/start", json={"app": "comfyui"})
    assert r.status_code == 502 and "Can't reach Vector" in r.json()["message"]


def test_screens_off_timer(setup):
    c, fake = setup
    r = c.post("/api/pcs/redline/display/timer", json={"minutes": 10}).json()
    assert r["ok"] and r["seconds_left"] == 600
    assert json.loads(fake.calls[-1].content) == {"minutes": 10, "cancel": False}
    assert not c.post("/api/pcs/redline/display/timer", json={"cancel": True}).json()["active"]
    assert c.post("/api/pcs/redline/display/timer", json={"minutes": 999}).status_code == 422


def test_blocker_act_passes_key_only(setup):
    c, fake = setup
    r = c.post("/api/pcs/redline/blockers/act", json={"key": "kde|Firefox|video|", "action": "close"}).json()
    assert r["ok"] and json.loads(fake.calls[-1].content) == {"key": "kde|Firefox|video|", "action": "close"}
    assert c.post("/api/pcs/redline/blockers/act", json={"key": "x", "action": "kill -9"}).status_code == 422


def test_old_agent_gets_update_hint(setup, monkeypatch):
    c, fake = setup
    orig = fake.__call__
    monkeypatch.setattr(
        FakeAgents,
        "__call__",
        lambda self, req: (
            httpx.Response(404, json={"detail": "Not Found"}) if req.url.path.endswith("/display/timer") else orig(req)
        ),
    )
    r = c.post("/api/pcs/redline/display/timer", json={"minutes": 5})
    assert r.status_code == 502 and "out of date" in r.json()["message"]


def test_agent_errors_are_plain_sentences():
    """Regression: a list-shaped FastAPI error used to reach the phone as a Python list."""
    from app.main import agent_error

    assert agent_error({"detail": [{"loc": ["body"], "msg": "field required"}]}).startswith("it didn't accept")
    assert agent_error({"detail": "No workflow called 'x'."}) == "No workflow called 'x'."
    assert agent_error({"ok": False, "message": "ComfyUI isn't answering."}) == "ComfyUI isn't answering."
    assert agent_error(["weird"]) == "request failed"
    assert agent_error({}) == "request failed"


def test_rc_inputs_are_size_limited(setup):
    c, fake = setup
    assert c.post("/api/pcs/redline/rc/start", json={"folder": "x" * 5000}).status_code == 422
    assert c.post("/api/pcs/redline/rc/stop", json={"session": "x" * 500}).status_code == 422
    assert not [r for r in fake.calls if "/rc/" in r.url.path]
