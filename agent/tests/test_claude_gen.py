import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from pcagent import claude_gen, comfy, config
from pcagent.main import create_app
from test_comfy import AUTH, BASIC, TOKEN, FakeComfy

# A small /object_info with the nodes BASIC uses (old and new dropdown formats).
OBJECT_INFO = {
    "KSampler": {
        "input": {
            "required": {
                "model": ["MODEL"],
                "seed": ["INT", {}],
                "steps": ["INT", {}],
                "cfg": ["FLOAT", {}],
                "sampler_name": [["euler", "dpmpp_2m"], {}],
                "scheduler": ["COMBO", {"options": ["normal", "karras"]}],
                "positive": ["CONDITIONING"],
                "negative": ["CONDITIONING"],
                "latent_image": ["LATENT"],
                "denoise": ["FLOAT", {}],
            }
        },
        "output": ["LATENT"],
        "category": "sampling",
    },
    "CheckpointLoaderSimple": {
        "input": {"required": {"ckpt_name": [["v1-5.safetensors", "sdxl.safetensors"], {}]}},
        "output": ["MODEL", "CLIP", "VAE"],
    },
    "LoraLoader": {
        "input": {"required": {"lora_name": [["anime.safetensors"], {}]}},
        "output": ["MODEL", "CLIP"],
    },
    "EmptyLatentImage": {
        "input": {"required": {"width": ["INT", {}], "height": ["INT", {}], "batch_size": ["INT", {}]}},
        "output": ["LATENT"],
    },
    "CLIPTextEncode": {"input": {"required": {"text": ["STRING", {}], "clip": ["CLIP"]}}, "output": ["CONDITIONING"]},
    "VAEDecode": {"input": {"required": {"samples": ["LATENT"], "vae": ["VAE"]}}, "output": ["IMAGE"]},
    "SaveImage": {
        "input": {"required": {"images": ["IMAGE"], "filename_prefix": ["STRING", {}]}},
        "output": [],
        "output_node": True,
    },
    "Weird/Node:Name": {"input": {}, "output": []},
}


def test_inventory_reads_both_dropdown_formats():
    inv = claude_gen.inventory(OBJECT_INFO)
    assert inv["Checkpoints"] == ["v1-5.safetensors", "sdxl.safetensors"]
    assert inv["LoRAs"] == ["anime.safetensors"]
    assert inv["Schedulers"] == ["normal", "karras"]


def test_validate_good_workflow():
    assert claude_gen.validate(BASIC, OBJECT_INFO) == []


def test_validate_finds_problems():
    g = json.loads(json.dumps(BASIC))
    g["4"]["inputs"]["ckpt_name"] = "missing.safetensors"
    g["3"]["inputs"]["scheduler"] = "nope"
    del g["5"]["inputs"]["height"]
    g["8"]["inputs"]["vae"] = ["4", 5]
    g["10"] = {"class_type": "MadeUpNode", "inputs": {}}
    del g["9"]
    errs = "\n".join(claude_gen.validate(g, OBJECT_INFO))
    assert "missing.safetensors" in errs and "v1-5.safetensors" in errs
    assert "'nope'" in errs
    assert "missing required input 'height'" in errs
    assert "only has 3 outputs" in errs
    assert "MadeUpNode" in errs
    assert "SaveImage" in errs


def test_validate_rejects_ui_save():
    assert "API format" in claude_gen.validate({"nodes": [], "links": []}, OBJECT_INFO)[0]


def test_workdir_layout(tmp_path):
    claude_gen.write_workdir(tmp_path / "w", OBJECT_INFO, [("Basic", BASIC)])
    listing = (tmp_path / "w" / "node-list.txt").read_text()
    assert "KSampler\tnodes/KSampler.json" in listing
    assert "Weird/Node:Name\tnodes/Weird_Node_Name.json" in listing
    assert json.loads((tmp_path / "w" / "nodes" / "KSampler.json").read_text())["KSampler"]["category"] == "sampling"
    assert "anime.safetensors" in (tmp_path / "w" / "inventory.md").read_text()
    assert (tmp_path / "w" / "workflows" / "Basic.json").exists()


def test_parse_result():
    out, sid = claude_gen.parse_result(
        {"type": "result", "subtype": "success", "session_id": "s1", "structured_output": {"prompt": "x"}}, 0, ""
    )
    assert out == {"prompt": "x"} and sid == "s1"
    out, _ = claude_gen.parse_result({"subtype": "success", "result": 'Here: {"prompt": "y", "note": "n"}'}, 0, "")
    assert out["prompt"] == "y"
    with pytest.raises(claude_gen.GenError, match="isn't signed in"):
        claude_gen.parse_result(
            {"subtype": "success", "is_error": True, "result": "Not logged in · Please run /login"}, 1, ""
        )
    with pytest.raises(claude_gen.GenError, match="without an answer"):
        claude_gen.parse_result(None, 1, "boom\n")
    with pytest.raises(claude_gen.GenError, match="longer than"):
        claude_gen.parse_result(None, -15, "", timed_out=True)


def test_step_lines():
    use = {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/nodes/LoraLoader.json"}}
    msg = {"message": {"content": [use]}}
    assert "LoraLoader" in claude_gen._step_from(msg)


class FakeClaude:
    """Stands in for `claude -p`: returns queued answers and records what it was asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def __call__(self, job, text, session):
        self.asked.append((text, session))
        return self.answers.pop(0), "sess-1"


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_gen, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(claude_gen, "find_claude", lambda _p="": "/usr/bin/claude")
    wf = tmp_path / "wf"
    wf.mkdir()
    (wf / "Basic.json").write_text(json.dumps(BASIC))

    def build(*answers):
        fake = FakeComfy()

        def handler(req):
            if req.url.path == "/object_info":
                return httpx.Response(200, json=OBJECT_INFO)
            return fake(req)

        cui = comfy.Comfy(
            "http://127.0.0.1:8188",
            [str(wf)],
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            ws_factory=None,
        )
        claude = FakeClaude(*answers)
        cfg = config.Config(token=TOKEN, services=config.DEFAULT_SERVICES)
        return TestClient(create_app(cfg, comfy_client=cui, claude_runner=claude)), fake, claude, wf

    return build


def wait(c, job_id):
    for _ in range(200):
        j = c.get(f"/api/v1/comfy/claude/{job_id}", headers=AUTH).json()
        if j["state"] != "working":
            return j
        time.sleep(0.02)
    raise AssertionError("job never finished")


def test_claude_picks_saved_workflow_and_generates(make):
    c, fake, claude, _ = make(
        {
            "action": "use",
            "workflow": "Basic",
            "prompt": "cozy cabin, snow, night",
            "negative": "blurry",
            "width": 1216,
            "height": 832,
            "note": "Used Basic.",
        }
    )
    r = c.post("/api/v1/comfy/claude", headers=AUTH, json={"idea": "cozy cabin"}).json()
    assert r["ok"]
    j = wait(c, r["id"])
    assert j["state"] == "done", j
    res = j["result"]
    assert res["workflow"] == "Basic" and res["prompt_id"] == "p1" and res["new_workflow"] is None
    sent = fake.prompts[0]["prompt"]
    assert sent["6"]["inputs"]["text"] == "cozy cabin, snow, night"
    assert (sent["5"]["inputs"]["width"], sent["5"]["inputs"]["height"]) == (1216, 832)
    assert "cozy cabin" in claude.asked[0][0] and '"Basic"' in claude.asked[0][0]


def test_claude_builds_new_workflow_after_a_fix(make):
    broken = json.loads(json.dumps(BASIC))
    broken["4"]["inputs"]["ckpt_name"] = "made-up.safetensors"
    base = {"action": "new", "new_workflow_name": "SDXL simple", "prompt": "a", "negative": "", "note": "n"}
    c, fake, claude, wf = make({**base, "new_workflow": broken}, {**base, "new_workflow": BASIC})
    r = c.post(
        "/api/v1/comfy/claude", headers=AUTH, json={"idea": "new one", "workflow": "__new__", "generate": False}
    ).json()
    j = wait(c, r["id"])
    assert j["state"] == "done", j
    assert j["result"]["new_workflow"] == "Claude - SDXL simple"
    assert "prompt_id" not in j["result"] and fake.prompts == []
    assert (wf / "Claude - SDXL simple.json").exists()
    fix_text, session = claude.asked[1]
    assert "made-up.safetensors" in fix_text and session == "sess-1"


def test_claude_gives_up_after_fixes(make):
    bad = {"1": {"class_type": "Nope", "inputs": {}}}
    ans = {"action": "new", "new_workflow": bad, "prompt": "a", "negative": "", "note": ""}
    c, _, claude, wf = make(ans, ans, ans)
    j = wait(c, c.post("/api/v1/comfy/claude", headers=AUTH, json={"idea": "x"}).json()["id"])
    assert j["state"] == "error" and "Nope" in j["message"]
    assert len(claude.asked) == 3 and not list(wf.glob("Claude - *"))


def test_claude_unknown_workflow_name(make):
    c, *_ = make()
    r = c.post("/api/v1/comfy/claude", headers=AUTH, json={"idea": "x", "workflow": "Missing"}).json()
    j = wait(c, r["id"])
    assert j["state"] == "error" and "Missing" in j["message"]


def test_claude_job_ids_checked(make):
    c, *_ = make()
    assert c.get("/api/v1/comfy/claude/../etc", headers=AUTH).status_code in (404, 422)
    assert c.get("/api/v1/comfy/claude/abc123", headers=AUTH).json()["state"] == "lost"
    assert c.post("/api/v1/comfy/claude", json={"idea": "x"}).status_code == 401
