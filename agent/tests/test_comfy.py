import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pcagent import comfy, config
from pcagent.main import create_app

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}

# The default ComfyUI text-to-image workflow, as "Export (API)" writes it.
BASIC = {
    "3": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 156680208700286,
            "steps": 20,
            "cfg": 8,
            "sampler_name": "euler",
            "scheduler": "normal",
            "denoise": 1,
            "model": ["4", 0],
            "positive": ["6", 0],
            "negative": ["7", 0],
            "latent_image": ["5", 0],
        },
    },
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "v1-5.safetensors"}},
    "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "beautiful scenery", "clip": ["4", 1]}},
    "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "text, watermark", "clip": ["4", 1]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "ComfyUI", "images": ["8", 0]}},
}

# A Flux-style workflow: SamplerCustomAdvanced + RandomNoise + guider + FluxGuidance.
FLUX = {
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat", "clip": ["11", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["10", 0]}},
    "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "flux", "images": ["8", 0]}},
    "13": {
        "class_type": "SamplerCustomAdvanced",
        "inputs": {
            "noise": ["25", 0],
            "guider": ["22", 0],
            "sampler": ["16", 0],
            "sigmas": ["17", 0],
            "latent_image": ["27", 0],
        },
    },
    "22": {"class_type": "BasicGuider", "inputs": {"model": ["30", 0], "conditioning": ["26", 0]}},
    "25": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
    "26": {"class_type": "FluxGuidance", "inputs": {"guidance": 3.5, "conditioning": ["6", 0]}},
    "27": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
}

UI_SAVE = {"nodes": [], "links": [], "version": 0.4}


def test_analyze_basic():
    a = comfy.analyze(BASIC)
    assert a["prompt"] == [("6", "text")]
    assert a["negative"] == [("7", "text")]
    assert a["size"] == "5" and (a["default_width"], a["default_height"]) == (512, 512)
    assert a["seed"] == [("3", "seed")]


def test_analyze_flux():
    a = comfy.analyze(FLUX)
    assert a["prompt"] == [("6", "text")]
    assert a["negative"] == []
    assert a["size"] == "27"
    assert a["seed"] == [("25", "noise_seed")]


def test_fill_changes_copy_only():
    g, seed = comfy.fill(BASIC, "a red fox", "blurry", 832, 1216, 7)
    assert g["6"]["inputs"]["text"] == "a red fox"
    assert g["7"]["inputs"]["text"] == "blurry"
    assert (g["5"]["inputs"]["width"], g["5"]["inputs"]["height"]) == (832, 1216)
    assert g["3"]["inputs"]["seed"] == 7 and seed == 7
    assert BASIC["6"]["inputs"]["text"] == "beautiful scenery"


def test_fill_random_seed_and_keep_defaults():
    g, seed = comfy.fill(FLUX, None, None, None, None, None)
    assert 0 <= seed <= comfy.MAX_SEED
    assert g["25"]["inputs"]["noise_seed"] == seed
    assert g["6"]["inputs"]["text"] == "a cat"


def test_clean_size():
    assert comfy.clean_size(1001) == 1000
    assert comfy.clean_size(10) == 64
    assert comfy.clean_size(None) is None


class FakeComfy:
    def __init__(self):
        self.prompts = []
        self.history = {}
        self.pending = []
        self.running = []
        self.posts = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if req.method == "POST":
            body = json.loads(req.content)
            self.posts.append((path, body))
            if path == "/prompt":
                self.prompts.append(body)
                if body["prompt"]["6"]["inputs"]["text"] == "BAD":
                    return httpx.Response(
                        400,
                        json={
                            "error": {"message": "Prompt outputs failed validation"},
                            "node_errors": {
                                "4": {
                                    "class_type": "CheckpointLoaderSimple",
                                    "errors": [{"details": "ckpt_name: 'x' not in list"}],
                                }
                            },
                        },
                    )
                return httpx.Response(200, json={"prompt_id": "p1", "number": 1, "node_errors": {}})
            return httpx.Response(200)
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {}})
        if path.startswith("/history/"):
            pid = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={pid: self.history[pid]} if pid in self.history else {})
        if path == "/queue":
            return httpx.Response(200, json={"queue_running": self.running, "queue_pending": self.pending})
        if path == "/view":
            assert req.url.params["filename"] == "ComfyUI_00001_.png"
            return httpx.Response(200, content=b"\x89PNG fake", headers={"content-type": "image/png"})
        return httpx.Response(404)


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "Basic.json").write_text(json.dumps(BASIC))
    (tmp_path / "Flux.json").write_text(json.dumps(FLUX))
    (tmp_path / "Wrong save.json").write_text(json.dumps(UI_SAVE))
    (tmp_path / "notes.txt").write_text("ignored")
    fake = FakeComfy()
    cui = comfy.Comfy(
        "http://127.0.0.1:8188",
        [str(tmp_path)],
        client=httpx.Client(transport=httpx.MockTransport(fake)),
        ws_factory=None,
    )
    cfg = config.Config(token=TOKEN, services=config.DEFAULT_SERVICES)
    return TestClient(create_app(cfg, comfy_client=cui)), fake, cui


def test_comfy_needs_token(setup):
    c, _, _ = setup
    assert c.get("/api/v1/comfy/workflows").status_code == 401


def test_list_workflows(setup):
    c, _, _ = setup
    j = c.get("/api/v1/comfy/workflows", headers=AUTH).json()
    assert j["online"] is True
    by = {w["name"]: w for w in j["workflows"]}
    assert set(by) == {"Basic", "Flux", "Wrong save"}
    assert by["Basic"]["ok"] and by["Basic"]["has_negative"] and by["Basic"]["width"] == 512
    assert by["Flux"]["ok"] and not by["Flux"]["has_negative"]
    assert not by["Wrong save"]["ok"] and "Export (API)" in by["Wrong save"]["problem"]


def test_generate_and_finish(setup):
    c, fake, _ = setup
    r = c.post(
        "/api/v1/comfy/generate",
        headers=AUTH,
        json={"workflow": "Basic", "prompt": "a fox", "width": 1024, "height": 1024, "seed": 5},
    ).json()
    assert r["ok"] and r["prompt_id"] == "p1" and r["seed"] == 5
    sent = fake.prompts[0]["prompt"]
    assert sent["6"]["inputs"]["text"] == "a fox" and sent["5"]["inputs"]["width"] == 1024
    assert sent["7"]["inputs"]["text"] == "text, watermark"  # negative untouched when not sent

    fake.pending = [[1, "p0", {}, {}, []], [2, "p1", {}, {}, []]]
    fake.running = [[0, "px", {}, {}, []]]
    j = c.get("/api/v1/comfy/jobs/p1", headers=AUTH).json()
    assert j["state"] == "queued" and j["ahead"] == 2

    fake.pending, fake.running = [], [[1, "p1", {}, {}, []]]
    assert c.get("/api/v1/comfy/jobs/p1", headers=AUTH).json()["state"] == "running"

    fake.history["p1"] = {
        "status": {"status_str": "success", "completed": True, "messages": []},
        "outputs": {"9": {"images": [{"filename": "ComfyUI_00001_.png", "subfolder": "", "type": "output"}]}},
    }
    j = c.get("/api/v1/comfy/jobs/p1", headers=AUTH).json()
    assert j["state"] == "done" and j["images"][0]["filename"] == "ComfyUI_00001_.png" and j["seed"] == 5

    img = c.get(
        "/api/v1/comfy/image",
        headers=AUTH,
        params={"filename": "ComfyUI_00001_.png", "subfolder": "", "type": "output"},
    )
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG")


def test_progress_from_websocket(setup):
    c, fake, cui = setup
    c.post("/api/v1/comfy/generate", headers=AUTH, json={"workflow": "Basic"})
    cui.on_message(json.dumps({"type": "executing", "data": {"node": "3", "prompt_id": "p1"}}))
    cui.on_message(json.dumps({"type": "progress", "data": {"value": 7, "max": 20, "prompt_id": "p1"}}))
    fake.running = [[1, "p1", {}, {}, []]]
    j = c.get("/api/v1/comfy/jobs/p1", headers=AUTH).json()
    assert (j["value"], j["max"], j["node"]) == (7, 20, "KSampler")


def test_errors_are_plain_words(setup):
    c, fake, _ = setup
    r = c.post("/api/v1/comfy/generate", headers=AUTH, json={"workflow": "Basic", "prompt": "BAD"})
    assert r.status_code == 400 and "not in list" in r.json()["detail"]
    r = c.post("/api/v1/comfy/generate", headers=AUTH, json={"workflow": "Wrong save"})
    assert r.status_code == 400 and "Export (API)" in r.json()["detail"]
    r = c.post("/api/v1/comfy/generate", headers=AUTH, json={"workflow": "../../etc/passwd"})
    assert r.status_code == 400
    fake.history["p9"] = {
        "status": {
            "status_str": "error",
            "messages": [["execution_error", {"node_type": "KSampler", "exception_message": "CUDA out of memory"}]],
        },
        "outputs": {},
    }
    j = c.get("/api/v1/comfy/jobs/p9", headers=AUTH).json()
    assert j["state"] == "error" and "out of memory" in j["message"]


def test_bad_image_names_refused(setup):
    c, _, _ = setup
    for params in (
        {"filename": "../x.png"},
        {"filename": "a.png", "subfolder": "../.."},
        {"filename": "a.png", "type": "input"},
    ):
        assert c.get("/api/v1/comfy/image", headers=AUTH, params=params).status_code == 400


def test_cancel(setup):
    c, fake, _ = setup
    assert c.post("/api/v1/comfy/cancel", headers=AUTH, json={"prompt_id": "p1"}).json()["ok"]
    assert ("/queue", {"delete": ["p1"]}) in fake.posts and ("/interrupt", {"prompt_id": "p1"}) in fake.posts
