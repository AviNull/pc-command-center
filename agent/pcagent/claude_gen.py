"""Claude mode for the Generate card: you type an idea, Claude Code does the rest.

Runs `claude -p` (Claude Code's headless mode) on this PC with your normal Claude
login, so there's no API key and no separate bill. Claude gets a folder that
describes this PC's ComfyUI (every node type, every model and LoRA, your saved
workflows), may only read that folder, and answers with:

  - which saved workflow to use, or a brand-new workflow it built, and
  - the prompt, negative prompt and size.

New workflows are checked against ComfyUI's own node list before they're used.
If something's wrong, Claude gets the problems back and fixes them (twice at most).
A new workflow is saved into the phone workflows folder as "Claude - <name>.json"
once it passes, so it shows up in Manual mode too.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import comfy
from .claude_rc import find_claude

log = logging.getLogger("pcagent.claude")

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser() / "pc-agent"
WORK_DIR = STATE_DIR / "claude-gen"
CLAUDE_TIMEOUT = 300  # seconds for one Claude run
MAX_FIXES = 2
NEW = "__new__"  # the phone's "make a new workflow" choice
MAX_INLINE_LIST = 400  # model lists longer than this stay in inventory.md only

# Where ComfyUI's core loader nodes list the files you have.
INVENTORY = [
    ("Checkpoints", "CheckpointLoaderSimple", "ckpt_name"),
    ("Diffusion models (UNET)", "UNETLoader", "unet_name"),
    ("GGUF diffusion models", "UnetLoaderGGUF", "unet_name"),
    ("LoRAs", "LoraLoader", "lora_name"),
    ("VAEs", "VAELoader", "vae_name"),
    ("Text encoders (CLIP / T5)", "CLIPLoader", "clip_name"),
    ("Upscale models", "UpscaleModelLoader", "model_name"),
    ("ControlNets", "ControlNetLoader", "control_net_name"),
    ("Samplers", "KSampler", "sampler_name"),
    ("Schedulers", "KSampler", "scheduler"),
]

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["use", "new"]},
        "workflow": {"type": "string", "description": "Name of the saved workflow to use (action=use)."},
        "new_workflow_name": {"type": "string", "description": "Short name for the new workflow (action=new)."},
        "new_workflow": {
            "type": "object",
            "description": "The new workflow in ComfyUI API format (action=new).",
        },
        "prompt": {"type": "string"},
        "negative": {"type": "string"},
        "width": {"type": "integer", "description": "0 = keep the workflow's size."},
        "height": {"type": "integer", "description": "0 = keep the workflow's size."},
        "note": {"type": "string", "description": "One or two plain sentences: what you picked and why."},
    },
    "required": ["action", "prompt", "negative", "note"],
}


class GenError(Exception):
    pass


# ---------------------------------------------------------------- what's installed


def options(spec: Any) -> list[str] | None:
    """Allowed values of a dropdown input in /object_info (old and new ComfyUI formats)."""
    if not isinstance(spec, list) or not spec:
        return None
    if isinstance(spec[0], list):
        return [str(o) for o in spec[0]]
    if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
        return [str(o) for o in spec[1].get("options") or []]
    return None


def _input_spec(info: dict, cls: str, key: str) -> Any:
    node = info.get(cls) or {}
    inputs = node.get("input") or {}
    for group in ("required", "optional"):
        spec = (inputs.get(group) or {}).get(key)
        if spec is not None:
            return spec
    return None


def inventory(info: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for label, cls, key in INVENTORY:
        opts = options(_input_spec(info, cls, key))
        if opts is not None:
            out[label] = opts
    # DualCLIPLoader lists the same text encoders; keep whichever list is longer.
    dual = options(_input_spec(info, "DualCLIPLoader", "clip_name1"))
    if dual and len(dual) > len(out.get("Text encoders (CLIP / T5)", [])):
        out["Text encoders (CLIP / T5)"] = dual
    return out


def _safe_name(cls: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.+-]", "_", cls)[:150] or "node"


def write_workdir(work: Path, info: dict, workflows: list[tuple[str, dict]]) -> dict[str, list[str]]:
    """Lay out ComfyUI's node list, models and saved workflows as files Claude can read."""
    if work.exists():
        shutil.rmtree(work)
    (work / "nodes").mkdir(parents=True)
    (work / "workflows").mkdir()
    lines = []
    used: set[str] = set()
    for cls in sorted(info, key=str.lower):
        node = info[cls] if isinstance(info[cls], dict) else {}
        fname = _safe_name(cls)
        while fname.lower() in used:
            fname += "_"
        used.add(fname.lower())
        (work / "nodes" / f"{fname}.json").write_text(json.dumps({cls: node}, indent=1))
        lines.append(f"{cls}\tnodes/{fname}.json\t{node.get('category', '')}\t{node.get('display_name', '')}")
    (work / "node-list.txt").write_text("class_type\tfile\tcategory\tdisplay name\n" + "\n".join(lines) + "\n")

    inv = inventory(info)
    md = ["# Files and choices installed in this ComfyUI", ""]
    for label, opts in inv.items():
        md += [f"## {label} ({len(opts)})", *(f"- {o}" for o in opts), ""]
    (work / "inventory.md").write_text("\n".join(md))

    for name, graph in workflows:
        (work / "workflows" / f"{_safe_name(name)}.json").write_text(json.dumps(graph, indent=1))
    return inv


def describe_workflow(name: str, graph: dict) -> str:
    a = comfy.analyze(graph)
    files = sorted(
        {
            str(v)
            for node in graph.values()
            if isinstance(node, dict)
            for k, v in (node.get("inputs") or {}).items()
            if isinstance(v, str) and (k.endswith("_name") or k.startswith("clip_name"))
        }
    )
    size = f"{a['default_width']}x{a['default_height']}" if a["default_width"] else "no size setting"
    bits = [
        f'- "{name}" (file workflows/{_safe_name(name)}.json)',
        f"  models/files: {', '.join(files) or 'none found'}",
        f"  size: {size}; negative prompt: {'yes' if a['negative'] else 'no'}",
    ]
    if a["default_prompt"]:
        bits.append(f"  its saved prompt: {a['default_prompt'][:300]!r}")
    return "\n".join(bits)


# ---------------------------------------------------------------- checking a new workflow


def validate(graph: Any, info: dict) -> list[str]:
    """Problems ComfyUI would complain about, in words Claude can act on."""
    if not isinstance(graph, dict) or not graph:
        return ["The workflow is empty or not an object of nodes."]
    if comfy.is_ui_format(graph):
        return ["That's the UI save format. Use API format: {node_id: {class_type, inputs}}."]
    errs: list[str] = []
    has_output = False
    for nid, node in graph.items():
        if not isinstance(node, dict) or "class_type" not in node:
            errs.append(f"Node {nid}: needs a class_type and inputs.")
            continue
        cls = node["class_type"]
        spec = info.get(cls)
        if not isinstance(spec, dict):
            errs.append(f"Node {nid}: '{cls}' isn't installed in this ComfyUI. Pick one from node-list.txt.")
            continue
        if spec.get("output_node"):
            has_output = True
        inputs = node.get("inputs") or {}
        if not isinstance(inputs, dict):
            errs.append(f"Node {nid} ({cls}): inputs must be an object.")
            continue
        required = (spec.get("input") or {}).get("required") or {}
        for key in required:
            if key not in inputs:
                errs.append(f"Node {nid} ({cls}): missing required input '{key}'.")
        for key, val in inputs.items():
            if isinstance(val, list) and len(val) == 2 and isinstance(val[1], int):
                src = graph.get(str(val[0]))
                if not isinstance(src, dict):
                    errs.append(f"Node {nid} ({cls}): input '{key}' links to node {val[0]}, which doesn't exist.")
                    continue
                outs = (info.get(src.get("class_type")) or {}).get("output") or []
                if outs and not 0 <= val[1] < len(outs):
                    errs.append(
                        f"Node {nid} ({cls}): input '{key}' uses output {val[1]} of node {val[0]}, "
                        f"which only has {len(outs)} outputs."
                    )
                continue
            opts = options(_input_spec(info, cls, key))
            if opts is not None and str(val) not in opts:
                shown = ", ".join(opts[:15]) + (" …" if len(opts) > 15 else "")
                errs.append(f"Node {nid} ({cls}): '{val}' isn't an allowed {key}. Allowed: {shown}")
    if not has_output:
        errs.append("The workflow has no output node. Add a SaveImage node.")
    elif not comfy.analyze(graph)["prompt"]:
        errs.append("Couldn't find the prompt text box from the sampler. Use CLIPTextEncode for the prompt.")
    return errs


# ---------------------------------------------------------------- the job


class GenJob:
    def __init__(self, idea: str, workflow: str, generate: bool):
        self.id = uuid.uuid4().hex[:12]
        self.idea = idea
        self.workflow = workflow
        self.generate = generate
        self.state = "working"  # working | done | error | cancelled
        self.step = "Starting…"
        self.started = time.time()
        self.result: dict = {}
        self.message = ""
        self.proc: subprocess.Popen | None = None
        self.cancelled = False

    def view(self) -> dict:
        out = {
            "id": self.id,
            "state": self.state,
            "step": self.step,
            "seconds": round(time.time() - self.started),
            "idea": self.idea,
        }
        if self.state == "done":
            out["result"] = self.result
        if self.message:
            out["message"] = self.message
        return out


class ClaudeGen:
    def __init__(self, cui: comfy.Comfy, claude_path: str = "", model: str = "", runner=None):
        self.cui = cui
        self.claude_path = claude_path
        self.model = model
        self.runner = runner or self._run_claude  # tests swap in a fake Claude
        self.jobs: dict[str, GenJob] = {}
        self.lock = threading.Lock()

    # --- API
    def start(self, idea: str, workflow: str = "", generate: bool = True) -> dict:
        idea = idea.strip()
        if not idea:
            return {"ok": False, "message": "Type an idea first."}
        with self.lock:
            busy = [j for j in self.jobs.values() if j.state == "working"]
            if busy:
                return {"ok": False, "message": "Claude is still working on the last idea.", "id": busy[0].id}
            if not find_claude(self.claude_path):
                return {
                    "ok": False,
                    "message": "Couldn't find Claude Code ('claude') on this PC. Install it, or set "
                    "claude_path in ~/.config/pc-agent/config.toml.",
                }
            for old in [k for k, j in self.jobs.items() if time.time() - j.started > 6 * 3600]:
                del self.jobs[old]
            job = GenJob(idea, workflow, generate)
            self.jobs[job.id] = job
        threading.Thread(target=self._work, args=(job,), name=f"claude-{job.id}", daemon=True).start()
        return {"ok": True, "id": job.id, "message": "Claude is on it."}

    def get(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if not job:
            msg = "This PC doesn't know that Claude job (the agent restarted?)."
            return {"ok": False, "state": "lost", "message": msg}
        return job.view()

    def cancel(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if not job or job.state != "working":
            return {"ok": True, "message": "Nothing to cancel."}
        job.cancelled = True
        proc = job.proc
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        job.state, job.message = "cancelled", "Cancelled."
        return {"ok": True, "message": "Cancelled."}

    # --- the work
    def _work(self, job: GenJob) -> None:
        try:
            self._do(job)
        except (GenError, comfy.ComfyError) as e:
            if not job.cancelled:
                job.state, job.message = "error", str(e)
        except Exception:
            log.exception("Claude mode failed")
            if not job.cancelled:
                job.state = "error"
                job.message = (
                    "Something went wrong on this PC. The details are in its log (journalctl --user -u pc-agent)."
                )
        finally:
            job.proc = None

    def _do(self, job: GenJob) -> None:
        job.step = "Looking at what's installed in ComfyUI…"
        info = self.cui.object_info()
        listed = [w for w in self.cui.workflows.list() if w.get("ok")]
        saved: list[tuple[str, dict]] = []
        for w in listed:
            try:
                saved.append((w["name"], self.cui.workflows.load(w["name"])))
            except comfy.ComfyError:
                pass
        if job.workflow not in ("", NEW) and job.workflow not in {n for n, _ in saved}:
            raise GenError(f"No workflow called '{job.workflow}' on this PC. Refresh and pick again.")
        inv = write_workdir(WORK_DIR, info, saved)
        if job.cancelled:
            return

        job.step = "Claude is thinking…"
        out, session = self.runner(job, self._task(job, inv, saved), None)
        if job.cancelled:
            return

        graph: dict | None = None
        name = ""
        for attempt in range(MAX_FIXES + 1):
            action = out.get("action")
            if job.workflow == NEW and action != "new":
                problems = ["The user asked for a NEW workflow. Set action to 'new' and build one."]
            elif action == "new":
                graph = out.get("new_workflow")
                problems = validate(graph, info)
            else:
                name = str(out.get("workflow") or job.workflow or "")
                if name not in {n for n, _ in saved}:
                    problems = [f"There's no saved workflow called '{name}'. Use one of the listed names exactly."]
                else:
                    graph, problems = dict(saved)[name], []
            if not problems and job.generate:
                try:
                    queued = self._queue(job, out, graph, name or "Claude workflow")
                except comfy.ComfyError as e:
                    if action != "new":
                        raise
                    problems = [str(e)]
                else:
                    break
            elif not problems:
                queued = None
                break
            if attempt == MAX_FIXES or job.cancelled:
                why = "; ".join(problems[:3])
                raise GenError(f"Claude's workflow still had problems after trying to fix them: {why}")
            job.step = f"Fixing the workflow ({attempt + 1} of {MAX_FIXES})…"
            fix = (
                "ComfyUI can't run that yet. Fix these problems and answer again in the same format:\n- "
                + "\n- ".join(problems[:20])
            )
            out, session = self.runner(job, fix, session)
            if job.cancelled:
                return

        saved_as = None
        if out.get("action") == "new" and graph is not None:
            saved_as = self._save(graph, str(out.get("new_workflow_name") or "workflow"))
            name = saved_as
        width, height = _size(out)
        job.result = {
            "workflow": name,
            "new_workflow": saved_as,
            "prompt": str(out.get("prompt") or ""),
            "negative": str(out.get("negative") or ""),
            "width": width,
            "height": height,
            "note": str(out.get("note") or "").strip(),
        }
        if queued:
            job.result.update(prompt_id=queued["prompt_id"], seed=queued.get("seed"))
        job.step = "Done."
        job.state = "done"

    def _queue(self, job: GenJob, out: dict, graph: dict | None, name: str) -> dict:
        job.step = "Sending it to ComfyUI…"
        width, height = _size(out)
        return self.cui.generate_graph(
            graph or {},
            name,
            str(out.get("prompt") or ""),
            str(out.get("negative") or ""),
            width,
            height,
            None,
        )

    def _save(self, graph: dict, name: str) -> str:
        folder = self.cui.workflows.folders[0]
        folder.mkdir(parents=True, exist_ok=True)
        base = "Claude - " + (re.sub(r"[^\w .()+-]", "", name).strip()[:60] or "workflow")
        stem, n = base, 2
        while (folder / f"{stem}.json").exists():
            stem, n = f"{base} {n}", n + 1
        (folder / f"{stem}.json").write_text(json.dumps(graph, indent=2))
        return stem

    def _task(self, job: GenJob, inv: dict[str, list[str]], saved: list[tuple[str, dict]]) -> str:
        if job.workflow == NEW:
            which = "The user wants a NEW workflow built for this (action must be 'new')."
        elif job.workflow:
            which = f"The user picked the saved workflow \"{job.workflow}\" (action must be 'use' with that name)."
        else:
            which = (
                "Pick the saved workflow that fits best (action 'use'). Only build a new one (action 'new') "
                "if the idea asks for it or none of them can do it."
            )
        inv_lines = []
        for label, opts in inv.items():
            shown = opts if len(opts) <= MAX_INLINE_LIST else [*opts[:MAX_INLINE_LIST], "… (full list in inventory.md)"]
            inv_lines.append(f"{label}: " + (", ".join(shown) or "none"))
        wf = "\n".join(describe_workflow(n, g) for n, g in saved) or "(none saved yet)"
        return f"""You're the "Claude mode" of an image-generation button on Jeff's phone. It runs ComfyUI on
his PC "{socket.gethostname()}".

Jeff's idea: {job.idea!r}

{which}

Write the positive prompt and negative prompt in the style that suits the model the workflow uses (for example
tag lists and quality/score tags for SDXL, Pony or Illustrious checkpoints; plain descriptive sentences for
Flux, SD3 or other T5-based models, which usually ignore a negative prompt). Look at the model file names and
the prompts already saved in his workflows for hints. Pick a width and height that suit the idea and the model
(multiples of 64; around 1 megapixel for SDXL and Flux), or 0 and 0 to keep the workflow's size.

Saved workflows (API format, in ./workflows):
{wf}

Installed models and choices (also in ./inventory.md):
{chr(10).join(inv_lines)}

Only if you build a new workflow:
- Write it in ComfyUI API format: {{"1": {{"class_type": "...", "inputs": {{...}}, "_meta": {{"title":
  "..."}}}}, ...}}. A link to another node's output is ["node_id", output_index].
- Use only node types listed in ./node-list.txt. Before using a node, read its file in ./nodes to get the
  exact input names, which are required, the allowed values and the output order. Don't guess input names.
- Use only model, LoRA and VAE files listed above, spelled exactly.
- Put the prompt in a CLIPTextEncode (or the model's usual text-encode node) wired to the sampler's positive
  input, and the negative the same way if the model uses one. Put the same text in the "prompt" and "negative"
  fields of your answer.
- End with a SaveImage node. Copying the structure of a saved workflow that already works for that model
  family is the safest start.
- Give it a short name (new_workflow_name) that says what it does, e.g. "SDXL anime + hires fix".

Don't change any files. Answer with the structured output: action, workflow or new_workflow +
new_workflow_name, prompt, negative, width, height, and a short friendly note for Jeff saying what you picked
and why (one or two sentences, no jargon)."""

    # --- running Claude Code
    def _run_claude(self, job: GenJob, text: str, session: str | None) -> tuple[dict, str | None]:
        claude = find_claude(self.claude_path)
        if not claude:
            raise GenError("Couldn't find Claude Code ('claude') on this PC.")
        cmd = [
            claude,
            "-p",
            text,
            "--output-format",
            "stream-json",
            "--verbose",
            "--json-schema",
            json.dumps(SCHEMA),
            "--tools",
            "Read,Grep,Glob",
            "--allowedTools",
            "Read,Grep,Glob",
            "--permission-mode",
            "dontAsk",
            "--strict-mcp-config",
            "--max-turns",
            "40",
        ]
        if self.model:
            cmd += ["--model", self.model]
        if session:
            cmd += ["--resume", session]
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(Path(claude).parent), env.get("PATH", "/usr/bin:/bin")])
        timed_out = threading.Event()

        def stop():
            timed_out.set()
            _kill(job.proc)

        with tempfile.TemporaryFile("w+") as errfile:
            job.proc = subprocess.Popen(
                cmd,
                cwd=WORK_DIR,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=errfile,
                text=True,
                start_new_session=True,
            )
            timer = threading.Timer(CLAUDE_TIMEOUT, stop)
            timer.start()
            result: dict | None = None
            try:
                assert job.proc.stdout is not None
                for line in job.proc.stdout:
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("type") == "result":
                        result = msg
                    elif msg.get("type") == "assistant" and not job.cancelled:
                        step = _step_from(msg)
                        if step:
                            job.step = step
                code = job.proc.wait()
            finally:
                timer.cancel()
            errfile.seek(0)
            err = errfile.read()[-4000:]
        if job.cancelled:
            return {}, session
        return parse_result(result, code, err, timed_out=timed_out.is_set())


def _kill(proc: subprocess.Popen | None) -> None:
    if proc and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass


def _size(out: dict) -> tuple[int | None, int | None]:
    try:
        w, h = int(out.get("width") or 0), int(out.get("height") or 0)
    except (TypeError, ValueError):
        return None, None
    if 64 <= w <= 4096 and 64 <= h <= 4096:
        return comfy.clean_size(w), comfy.clean_size(h)
    return None, None


def _step_from(msg: dict) -> str:
    """A short "what Claude is doing" line from a stream-json assistant message."""
    for block in (msg.get("message") or {}).get("content") or []:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        inp = block.get("input") or {}
        path = str(inp.get("file_path") or inp.get("path") or "")
        stem = Path(path).stem
        if "/nodes/" in path or path.startswith("nodes/"):
            return f"Claude is checking the {stem} node…"
        if "/workflows/" in path or path.startswith("workflows/"):
            return f"Claude is reading your “{stem}” workflow…"
        if "inventory" in path:
            return "Claude is looking through your models…"
        if block.get("name") in ("Grep", "Glob"):
            return "Claude is searching the node list…"
        if block.get("name") == "StructuredOutput":
            return "Claude is writing it up…"
        return "Claude is reading…"
    return ""


def parse_result(result: dict | None, code: int, stderr: str, timed_out: bool = False) -> tuple[dict, str | None]:
    if timed_out:
        raise GenError(f"Claude took longer than {CLAUDE_TIMEOUT // 60} minutes, so I stopped it. Try a simpler idea.")
    if not result:
        tail = (stderr or "").strip().splitlines()[-1:] or [f"exit code {code}"]
        raise GenError(f"Claude Code stopped without an answer ({tail[0][:200]}).")
    session = result.get("session_id")
    text = str(result.get("result") or "")
    if result.get("is_error") or result.get("subtype") not in (None, "success"):
        low = text.lower()
        if any(w in low for w in ("log in", "login", "signed in", "authenticat", "/login", "api key")):
            raise GenError(
                "Claude Code isn't signed in for background use on this PC. Open Konsole, run "
                "'claude', log in, then try again."
            )
        if "limit" in low:
            raise GenError(f"Claude says you've hit a usage limit: {text[:200]}")
        raise GenError(f"Claude Code hit a problem: {text[:300] or result.get('subtype') or 'unknown'}")
    out = result.get("structured_output")
    if not isinstance(out, dict):
        try:
            out = json.loads(text[text.index("{") : text.rindex("}") + 1])
        except ValueError:
            out = None
    if not isinstance(out, dict) or "prompt" not in out:
        raise GenError("Claude answered, but not in the expected format. Try again.")
    return out, session
