"""Load the agent's config file (~/.config/pc-agent/config.toml)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path(os.environ.get("PC_AGENT_CONFIG", "~/.config/pc-agent/config.toml")).expanduser()


@dataclass
class Service:
    name: str
    port: int | None = None
    match: list[str] = field(default_factory=list)  # lowercase substrings of the process command line
    start: str = ""  # shell command that starts it; blank = remember how you started it / look for it
    workdir: str = ""  # folder the start command runs in (blank = your home folder)
    stop_timeout: int = 20  # seconds to wait for a clean exit before force-stopping
    controls: bool = True  # show Start/Stop buttons for it
    unit: str = ""  # a systemd user service to start/stop (blank = look for a usual one)
    stop: str = ""  # optional shell command that stops it (default: stop its unit / its processes)
    conflicts: list[str] = field(default_factory=list)  # app names to stop first (e.g. sharing the GPU)

    @property
    def id(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-") or "app"


@dataclass
class Config:
    token: str
    port: int = 8765
    bind: str = "tailscale"  # "tailscale", or an explicit IP such as "127.0.0.1"
    allow_power: bool = True
    services: list[Service] = field(default_factory=list)
    rc_roots: list[str] = field(default_factory=list)  # every subfolder of these is pickable
    rc_folders: list[str] = field(default_factory=list)  # extra single folders
    claude_path: str = ""  # blank = find it automatically
    claude_model: str = ""  # model for the Generate card's Claude mode (blank = Claude Code's default)
    comfy_url: str = "http://127.0.0.1:8188"
    comfy_workflows: list[str] = field(default_factory=lambda: [str(DEFAULT_WORKFLOWS)])
    hidden_services: list[str] = field(default_factory=list)


DEFAULT_WORKFLOWS = Path("~/ComfyUI Phone Workflows").expanduser()

DEFAULT_SERVICES = [
    Service("ComfyUI", 8188, ["comfyui"]),
    Service("Kobold", 5001, ["kobold"]),
    Service("Lumiverse", 7860, ["lumiverse"]),
]


def load(path: Path = DEFAULT_PATH) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    token = str(raw.get("token", "")).strip()
    if len(token) < 16:
        raise SystemExit(f"{path}: 'token' is missing or too short (need 16+ characters)")
    services = [
        Service(
            name=s["name"],
            port=s.get("port"),
            match=[m.lower() for m in s.get("match", [])],
            start=str(s.get("start", "")).strip(),
            workdir=str(Path(s["workdir"]).expanduser()) if s.get("workdir") else "",
            stop_timeout=max(1, min(int(s.get("stop_timeout", 20)), 300)),
            controls=bool(s.get("controls", True)),
            unit=str(s.get("unit", "")).strip(),
            stop=str(s.get("stop", "")).strip(),
            conflicts=[str(c) for c in s.get("conflicts", [])],
        )
        for s in raw.get("services", [])
    ] or list(DEFAULT_SERVICES)
    # `hidden = true`: this PC doesn't have that app, so leave it off the page entirely.
    hidden = {str(s["name"]) for s in raw.get("services", []) if s.get("hidden")}
    return Config(
        token=token,
        port=int(raw.get("port", 8765)),
        bind=str(raw.get("bind", "tailscale")),
        allow_power=bool(raw.get("allow_power", True)),
        services=[s for s in services if s.name not in hidden],
        hidden_services=sorted(hidden),
        rc_roots=[str(Path(p).expanduser()) for p in raw.get("rc_roots", [])],
        rc_folders=[str(Path(p).expanduser()) for p in raw.get("rc_folders", [])],
        claude_path=str(raw.get("claude_path", "")),
        claude_model=str(raw.get("claude_model", "")).strip(),
        comfy_url=str(raw.get("comfy_url", "http://127.0.0.1:8188")).rstrip("/"),
        comfy_workflows=[str(Path(p).expanduser()) for p in raw.get("comfy_workflows", [])] or [str(DEFAULT_WORKFLOWS)],
    )
