"""Generate images with this PC's ComfyUI, straight through its HTTP API.

Workflows are files saved from ComfyUI with "Export (API)". The agent finds the
prompt boxes, image size and seed inside them on its own, so they need no editing:

  sampler (KSampler & friends)
    ├─ positive / negative  →  follow the links back to the text box(es)
    ├─ latent_image         →  follow back to the node with width / height
    └─ seed / noise_seed    →  (or through a RandomNoise node)

Progress comes from ComfyUI's websocket; the finished image from /history and /view.
"""

from __future__ import annotations

import copy
import json
import logging
import random
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

log = logging.getLogger("pcagent.comfy")

TEXT_KEYS = ("text", "text_g", "text_l", "t5xxl", "clip_l", "prompt")
SEED_KEYS = ("seed", "noise_seed")
MAX_SEED = 2**53 - 1  # stays exact in the phone's JavaScript
MAX_DEPTH = 12
TIMEOUT = httpx.Timeout(10.0, connect=3.0)


class ComfyError(Exception):
    """Something went wrong; the message is plain words for the phone."""


# ---------------------------------------------------------------- workflows


def _node(graph: dict, ref: Any) -> tuple[str, dict] | None:
    """A link in API format is [node_id, output_index]."""
    if isinstance(ref, list) and len(ref) == 2 and str(ref[0]) in graph:
        nid = str(ref[0])
        node = graph[nid]
        return (nid, node) if isinstance(node, dict) else None
    return None


def _links(node: dict) -> list:
    return [v for v in (node.get("inputs") or {}).values() if isinstance(v, list) and len(v) == 2]


def _find_text(graph: dict, ref: Any, depth: int = 0, seen: set | None = None) -> list[tuple[str, str]]:
    """Walk back from a conditioning link to the node(s) holding the prompt text.

    Returns (node_id, input_key) pairs. Follows through things like FluxGuidance,
    ConditioningCombine and primitive/string nodes.
    """
    seen = seen if seen is not None else set()
    found = _node(graph, ref)
    if not found or depth > MAX_DEPTH:
        return []
    nid, node = found
    if nid in seen:
        return []
    seen.add(nid)
    inputs = node.get("inputs") or {}
    hits = []
    for key in TEXT_KEYS:
        val = inputs.get(key)
        if isinstance(val, str):
            hits.append((nid, key))
        elif isinstance(val, list):
            # Text comes from another node (e.g. a String primitive): edit that one.
            hits += _find_text_source(graph, val, depth + 1, seen)
    if hits:
        return hits
    for link in _links(node):
        hits += _find_text(graph, link, depth + 1, seen)
    return hits


def _find_text_source(graph: dict, ref: Any, depth: int, seen: set) -> list[tuple[str, str]]:
    found = _node(graph, ref)
    if not found or depth > MAX_DEPTH or found[0] in seen:
        return []
    nid, node = found
    seen.add(nid)
    inputs = node.get("inputs") or {}
    for key in ("value", "string", "text", "prompt"):
        if isinstance(inputs.get(key), str):
            return [(nid, key)]
    return []


def _find_size(graph: dict, ref: Any, depth: int = 0, seen: set | None = None) -> tuple[str, dict] | None:
    seen = seen if seen is not None else set()
    found = _node(graph, ref)
    if not found or depth > MAX_DEPTH or found[0] in seen:
        return None
    nid, node = found
    seen.add(nid)
    inputs = node.get("inputs") or {}
    if isinstance(inputs.get("width"), (int, float)) and isinstance(inputs.get("height"), (int, float)):
        return nid, node
    for link in _links(node):
        hit = _find_size(graph, link, depth + 1, seen)
        if hit:
            return hit
    return None


def _find_seed(graph: dict, node: dict) -> list[tuple[str, str]]:
    inputs = node.get("inputs") or {}
    hits = []
    for key in SEED_KEYS:
        val = inputs.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return [("self", key)]
        found = _node(graph, val)
        if found:  # seed comes from a primitive / seed node
            sid, snode = found
            for k in ("seed", "noise_seed", "value"):
                if isinstance((snode.get("inputs") or {}).get(k), (int, float)):
                    hits.append((sid, k))
                    break
    noise = _node(graph, inputs.get("noise"))  # SamplerCustomAdvanced -> RandomNoise
    if noise:
        hits += [(noise[0], k) for k in SEED_KEYS if isinstance((noise[1].get("inputs") or {}).get(k), (int, float))]
    return hits


def analyze(graph: dict) -> dict:
    """Find where the prompt, negative prompt, size and seed live in a workflow."""
    samplers = []
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        is_sampler = ("positive" in inputs or "guider" in inputs) and (
            any(k in inputs for k in SEED_KEYS) or "noise" in inputs or "latent_image" in inputs
        )
        if is_sampler:
            samplers.append((nid, node))
    # Several samplers (e.g. a hires-fix pass): the first one in the file is the main one.
    samplers.sort(key=lambda s: _sort_key(s[0]))

    pos: list = []
    neg: list = []
    size = None
    seeds: list = []
    for nid, node in samplers:
        inputs = node["inputs"]
        cond_pos, cond_neg = inputs.get("positive"), inputs.get("negative")
        guider = _node(graph, inputs.get("guider"))
        if guider:
            gi = guider[1].get("inputs") or {}
            cond_pos = gi.get("positive", gi.get("conditioning"))
            cond_neg = gi.get("negative")
        if not pos and cond_pos is not None:
            pos = _find_text(graph, cond_pos)
        if not neg and cond_neg is not None:
            neg = [t for t in _find_text(graph, cond_neg) if t not in pos]
        if size is None and "latent_image" in inputs:
            size = _find_size(graph, inputs["latent_image"])
        for sid, key in _find_seed(graph, node):
            ref = (nid if sid == "self" else sid, key)
            if ref not in seeds:
                seeds.append(ref)

    if not pos:  # no sampler we understand: fall back to text boxes titled "positive"/"negative"
        for nid, node in graph.items():
            title = str((node.get("_meta") or {}).get("title", "")).lower() if isinstance(node, dict) else ""
            inputs = (node.get("inputs") or {}) if isinstance(node, dict) else {}
            keys = [(nid, k) for k in TEXT_KEYS if isinstance(inputs.get(k), str)]
            if keys and "neg" in title:
                neg += keys
            elif keys and not pos:
                pos += keys

    def read(ref):
        return graph[ref[0]]["inputs"][ref[1]]

    return {
        "prompt": pos,
        "negative": neg,
        "size": size[0] if size else None,
        "seed": seeds,
        "default_prompt": read(pos[0]) if pos else "",
        "default_negative": read(neg[0]) if neg else "",
        "default_width": int(size[1]["inputs"]["width"]) if size else None,
        "default_height": int(size[1]["inputs"]["height"]) if size else None,
    }


def _sort_key(nid: str):
    return (0, int(nid), "") if nid.isdigit() else (1, 0, nid)


def is_ui_format(data: Any) -> bool:
    return isinstance(data, dict) and "nodes" in data and "links" in data


class Workflows:
    def __init__(self, folders: list[str]):
        self.folders = [Path(f).expanduser() for f in folders]

    def _files(self) -> dict[str, Path]:
        out: dict[str, Path] = {}
        for folder in self.folders:
            if not folder.is_dir():
                continue
            for p in sorted(folder.glob("*.json"), key=lambda p: p.name.lower()):
                out.setdefault(p.stem, p)
        return out

    def list(self) -> list[dict]:
        items = []
        for name, path in self._files().items():
            item: dict[str, Any] = {"name": name, "file": path.name}
            try:
                graph = json.loads(path.read_text())
            except (OSError, ValueError) as e:
                items.append({**item, "ok": False, "problem": f"Can't read this file ({e.__class__.__name__})."})
                continue
            if is_ui_format(graph):
                items.append(
                    {
                        **item,
                        "ok": False,
                        "problem": "This is a normal save. In ComfyUI use File > Export (API) instead.",
                    }
                )
                continue
            if not isinstance(graph, dict):
                items.append({**item, "ok": False, "problem": "This doesn't look like a ComfyUI workflow."})
                continue
            a = analyze(graph)
            items.append(
                {
                    **item,
                    "ok": True,
                    "problem": None
                    if a["prompt"]
                    else "Couldn't find the prompt box; the prompt you type will be ignored.",
                    "has_prompt": bool(a["prompt"]),
                    "has_negative": bool(a["negative"]),
                    "has_size": a["size"] is not None,
                    "has_seed": bool(a["seed"]),
                    "prompt": a["default_prompt"],
                    "negative": a["default_negative"],
                    "width": a["default_width"],
                    "height": a["default_height"],
                }
            )
        return items

    def load(self, name: str) -> dict:
        path = self._files().get(name)
        if not path:
            raise ComfyError(f"No workflow called '{name}'. Refresh the list and pick again.")
        try:
            graph = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise ComfyError(f"Couldn't read {path.name}: {e}") from e
        if is_ui_format(graph):
            raise ComfyError(f"{path.name} is a normal save. Re-export it with File > Export (API).")
        if not isinstance(graph, dict):
            raise ComfyError(f"{path.name} doesn't look like a ComfyUI workflow.")
        return graph


def fill(
    graph: dict, prompt: str | None, negative: str | None, width: int | None, height: int | None, seed: int | None
) -> tuple[dict, int | None]:
    """Return a copy of the workflow with the phone's values put in, and the seed used."""
    g = copy.deepcopy(graph)
    a = analyze(g)
    if prompt is not None:
        for nid, key in a["prompt"]:
            g[nid]["inputs"][key] = prompt
    if negative is not None:
        for nid, key in a["negative"]:
            g[nid]["inputs"][key] = negative
    if a["size"] and width and height:
        g[a["size"]]["inputs"]["width"] = width
        g[a["size"]]["inputs"]["height"] = height
    used = None
    if a["seed"]:
        used = seed if seed is not None else random.randint(0, MAX_SEED)
        for nid, key in a["seed"]:
            g[nid]["inputs"][key] = used
    return g, used


def clean_size(v: int | None) -> int | None:
    if v is None:
        return None
    return max(64, min(4096, int(round(v / 8)) * 8))


# ---------------------------------------------------------------- jobs


class Job:
    def __init__(self, prompt_id: str, workflow: str, seed: int | None):
        self.prompt_id = prompt_id
        self.workflow = workflow
        self.seed = seed
        self.started = time.time()
        self.value = 0
        self.max = 0
        self.node_class = ""
        self.done = False


class Comfy:
    def __init__(self, url: str, folders: list[str], client: httpx.Client | None = None, ws_factory=None):
        self.url = url.rstrip("/")
        self.workflows = Workflows(folders)
        self.http = client or httpx.Client(timeout=TIMEOUT)
        self.client_id = str(uuid.uuid4())
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.ws_factory = ws_factory if ws_factory is not None else _default_ws
        self._ws_thread: threading.Thread | None = None
        self._graphs: dict[str, dict] = {}

    # --- talking to ComfyUI
    def _get(self, path: str) -> Any:
        try:
            r = self.http.get(self.url + path)
        except httpx.HTTPError as e:
            raise ComfyError("ComfyUI isn't answering. Is it running?") from e
        if r.status_code >= 400:
            raise ComfyError(f"ComfyUI said {r.status_code} for {path}.")
        return r.json()

    def _post(self, path: str, body: Any) -> httpx.Response:
        try:
            return self.http.post(self.url + path, json=body)
        except httpx.HTTPError as e:
            raise ComfyError("ComfyUI isn't answering. Is it running?") from e

    def online(self) -> bool:
        try:
            return self.http.get(self.url + "/system_stats", timeout=2.0).status_code == 200
        except httpx.HTTPError:
            return False

    def object_info(self) -> dict:
        """Every node type this ComfyUI has, with its inputs and allowed values (models, LoRAs…)."""
        try:
            r = self.http.get(self.url + "/object_info", timeout=httpx.Timeout(60.0, connect=3.0))
        except httpx.HTTPError as e:
            raise ComfyError("ComfyUI isn't answering. Start it first.") from e
        if r.status_code != 200:
            raise ComfyError(f"ComfyUI said {r.status_code} when asked what's installed.")
        data = r.json()
        if not isinstance(data, dict):
            raise ComfyError("ComfyUI gave an odd answer when asked what's installed.")
        return data

    def info(self) -> dict:
        return {
            "online": self.online(),
            "url": self.url,
            "folders": [str(f) for f in self.workflows.folders],
            "workflows": self.workflows.list(),
        }

    # --- generate
    def generate(
        self,
        workflow: str,
        prompt: str | None,
        negative: str | None,
        width: int | None,
        height: int | None,
        seed: int | None,
    ) -> dict:
        graph = self.workflows.load(workflow)
        return self.generate_graph(graph, workflow, prompt, negative, width, height, seed)

    def generate_graph(
        self,
        graph: dict,
        workflow: str,
        prompt: str | None,
        negative: str | None,
        width: int | None,
        height: int | None,
        seed: int | None,
    ) -> dict:
        """Queue a workflow that may not be saved as a file yet (Claude mode tries new ones first)."""
        filled, used = fill(graph, prompt, negative, clean_size(width), clean_size(height), seed)
        self._ensure_ws()
        r = self._post("/prompt", {"prompt": filled, "client_id": self.client_id})
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or "prompt_id" not in data:
            raise ComfyError("ComfyUI refused the workflow: " + _explain(data))
        pid = data["prompt_id"]
        with self.lock:
            self._prune()
            self.jobs[pid] = Job(pid, workflow, used)
            self._graphs[workflow] = graph
        return {"ok": True, "prompt_id": pid, "seed": used, "message": "Sent to ComfyUI."}

    def job(self, prompt_id: str) -> dict:
        job = self.jobs.get(prompt_id)
        hist = self._get(f"/history/{prompt_id}")
        entry = hist.get(prompt_id) if isinstance(hist, dict) else None
        base = {"prompt_id": prompt_id, "seed": job.seed if job else None}
        if entry:
            status = entry.get("status") or {}
            if job:
                job.done = True
            if status.get("status_str") == "error":
                return {**base, "state": "error", "message": _history_error(status)}
            images = _images(entry.get("outputs") or {})
            if not images:
                return {
                    **base,
                    "state": "error",
                    "message": "Finished, but the workflow made no image. Does it have a Save Image node?",
                }
            return {**base, "state": "done", "images": images}

        queue = self._get("/queue")
        running = [q[1] for q in queue.get("queue_running", []) if len(q) > 1]
        pending = sorted((q for q in queue.get("queue_pending", []) if len(q) > 1), key=lambda q: q[0])
        if prompt_id in running:
            out = {**base, "state": "running", "value": 0, "max": 0, "node": ""}
            if job:
                out.update(value=job.value, max=job.max, node=job.node_class)
            return out
        ids = [q[1] for q in pending]
        if prompt_id in ids:
            return {**base, "state": "queued", "ahead": ids.index(prompt_id) + len(running)}
        # Not in history or queue: ComfyUI may be writing history right now, or the job was lost.
        if job and time.time() - job.started < 10:
            return {**base, "state": "queued", "ahead": 0}
        return {
            **base,
            "state": "lost",
            "message": "ComfyUI doesn't know this job anymore (it may have restarted or been cancelled).",
        }

    def cancel(self, prompt_id: str) -> dict:
        self._post("/queue", {"delete": [prompt_id]})
        self._post("/interrupt", {"prompt_id": prompt_id})
        return {"ok": True, "message": "Cancelled."}

    def image(self, filename: str, subfolder: str, kind: str) -> tuple[bytes, str]:
        if (
            kind not in ("output", "temp")
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or ".." in subfolder.split("/")
            or subfolder.startswith("/")
        ):
            raise ComfyError("Bad image name.")
        q = urlencode({"filename": filename, "subfolder": subfolder, "type": kind})
        try:
            r = self.http.get(f"{self.url}/view?{q}", timeout=httpx.Timeout(60.0, connect=3.0))
        except httpx.HTTPError as e:
            raise ComfyError("ComfyUI isn't answering. Is it running?") from e
        if r.status_code != 200:
            raise ComfyError("ComfyUI couldn't find that image.")
        return r.content, r.headers.get("content-type", "image/png")

    def _prune(self) -> None:
        cutoff = time.time() - 6 * 3600
        for pid in [p for p, j in self.jobs.items() if j.started < cutoff]:
            del self.jobs[pid]

    # --- live progress over ComfyUI's websocket
    def _ensure_ws(self) -> None:
        if self.ws_factory is None:
            return
        if self._ws_thread and self._ws_thread.is_alive():
            return
        self._ws_thread = threading.Thread(target=self._ws_loop, name="comfy-ws", daemon=True)
        self._ws_thread.start()
        time.sleep(0.3)  # give it a moment to connect so we don't miss the start

    def _ws_loop(self) -> None:
        ws_url = self.url.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        ws_url += f"/ws?clientId={self.client_id}"
        try:
            for msg in self.ws_factory(ws_url):
                self.on_message(msg)
        except Exception as e:  # progress is a nice-to-have; status still works without it
            log.info("ComfyUI progress feed stopped: %s", e)

    def on_message(self, raw: str | bytes) -> None:
        if isinstance(raw, bytes):  # preview images; we don't use them
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        data = msg.get("data") or {}
        job = self.jobs.get(data.get("prompt_id", ""))
        if not job:
            return
        kind = msg.get("type")
        if kind == "progress":
            job.value, job.max = int(data.get("value", 0)), int(data.get("max", 0))
        elif kind == "executing":
            if data.get("node") is None:
                job.done = True
            else:
                job.node_class = self._class_of(job, str(data.get("node")))
                job.value = job.max = 0
        elif kind in ("execution_success", "execution_error", "execution_interrupted"):
            job.done = True

    def _class_of(self, job: Job, node_id: str) -> str:
        try:
            graph = self._graphs.get(job.workflow) or self.workflows.load(job.workflow)
            self._graphs[job.workflow] = graph
            node = graph.get(node_id.split(":")[0]) or {}
            return str((node.get("_meta") or {}).get("title") or node.get("class_type") or "")
        except ComfyError:
            return ""


def _default_ws(url: str):
    """Yield websocket messages from ComfyUI until it closes or goes quiet for 10 minutes."""
    from websockets.sync.client import connect

    with connect(url, open_timeout=3, max_size=None) as ws:
        while True:
            try:
                yield ws.recv(timeout=600)
            except TimeoutError:
                return


def _images(outputs: dict) -> list[dict]:
    saved, temp = [], []
    for out in outputs.values():
        for img in (out or {}).get("images", []) or []:
            if not isinstance(img, dict) or "filename" not in img:
                continue
            item = {
                "filename": img["filename"],
                "subfolder": img.get("subfolder", ""),
                "type": img.get("type", "output"),
            }
            (saved if item["type"] == "output" else temp).append(item)
    return saved or temp


def _explain(data: dict) -> str:
    err = data.get("error")
    msg = err.get("message") if isinstance(err, dict) else (str(err) if err else "")
    details = []
    for node in (data.get("node_errors") or {}).values():
        for e in node.get("errors", [])[:2]:
            d = e.get("details") or e.get("message")
            if d:
                details.append(f"{node.get('class_type', 'node')}: {d}")
    text = msg or "unknown problem"
    if details:
        text += " (" + "; ".join(details[:3]) + ")"
    return text


def _history_error(status: dict) -> str:
    for kind, data in status.get("messages") or []:
        if kind == "execution_error" and isinstance(data, dict):
            node, err = data.get("node_type", "a node"), data.get("exception_message", "").strip()
            return f"ComfyUI hit an error in {node}: {err}"
        if kind == "execution_interrupted":
            return "Cancelled."
    return "ComfyUI hit an error. Check the ComfyUI window for details."
