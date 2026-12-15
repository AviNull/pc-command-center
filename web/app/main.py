"""Control page server. The phone only talks to this; this talks to the PC agents.

Agent tokens stay here on the server and never reach the browser.
Run with:  python -m app.main
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, config, wol

log = logging.getLogger("pcpage")
STATIC = Path(__file__).parent / "static"

FAST = httpx.Timeout(8.0, connect=4.0)
SLOW = httpx.Timeout(45.0, connect=4.0)  # rc/start waits up to ~25 s for Claude's link


class DisplayReq(BaseModel):
    state: Literal["on", "off"]


class TimerReq(BaseModel):
    minutes: float | None = Field(default=None, gt=0, le=240)
    cancel: bool = False


class BlockerActReq(BaseModel):
    key: str = Field(max_length=1000)
    action: Literal["close", "pause"]


class PowerReq(BaseModel):
    action: Literal["reboot", "shutdown"]
    confirm: bool = False


class RcStartReq(BaseModel):
    folder: str = Field(max_length=4096)


class RcStopReq(BaseModel):
    session: str = Field(max_length=200)


class ComfyGenerateReq(BaseModel):
    workflow: str = Field(max_length=200)
    prompt: str | None = Field(default=None, max_length=20000)
    negative: str | None = Field(default=None, max_length=20000)
    width: int | None = Field(default=None, ge=64, le=4096)
    height: int | None = Field(default=None, ge=64, le=4096)
    seed: int | None = Field(default=None, ge=0, le=2**53 - 1)


class ComfyCancelReq(BaseModel):
    prompt_id: str = Field(max_length=100)


class ClaudeGenReq(BaseModel):
    idea: str = Field(min_length=1, max_length=4000)
    workflow: str = Field(default="", max_length=200)
    generate: bool = True


class ClaudeCancelReq(BaseModel):
    id: str = Field(pattern=r"^[a-f0-9]{1,40}$")


class AppReq(BaseModel):
    app: str = Field(max_length=64, pattern=r"^[a-z0-9-]+$")


SAFE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
IMAGE_TIMEOUT = httpx.Timeout(60.0, connect=4.0)


FORBIDDEN_PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>PC Command Center</title>
<body style="font:18px system-ui;background:#0f1115;color:#e8e8ea;padding:2rem;max-width:32rem">
<h2>Open this through Tailscale</h2>
<p>For safety this page only answers on its Tailscale address (the one starting with <b>100.</b>).</p>
<p>Turn Tailscale on, then open the page's <b>https://….ts.net</b> address
(or <b>http://&lt;home-lab Tailscale IP&gt;:{port}</b>).</p>
<p style="color:#9aa">Your address was {ip}.</p>"""


def agent_error(data: Any) -> str:
    """A plain sentence from an agent's error reply. FastAPI's own errors put a list in "detail"."""
    if not isinstance(data, dict):
        return "request failed"
    msg = data.get("message") or data.get("detail")
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    if isinstance(msg, list):
        return "it didn't accept that request. Its agent may be out of date: re-run the install line on it."
    return "request failed"


def create_app(
    settings: config.Settings,
    transport: httpx.AsyncBaseTransport | None = None,
    wol_send: Callable[[str, str | None], list[str]] = wol.send,
) -> FastAPI:
    pcs = {pc.id: pc for pc in settings.pcs}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.http = httpx.AsyncClient(transport=transport, timeout=FAST)
        yield
        await app.state.http.aclose()

    app = FastAPI(
        title="PC Command Center",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.client.host if request.client else None
        if not config.client_allowed(host, settings.allow_any):
            return HTMLResponse(FORBIDDEN_PAGE.format(port=settings.port, ip=host), status_code=403)
        # Writes must be JSON: a plain cross-site form post can't send that without a CORS preflight.
        if request.method == "POST" and not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"ok": False, "message": "Requests must be JSON."}, status_code=415)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    def get_pc(pc_id: str) -> config.PC:
        pc = pcs.get(pc_id)
        if not pc:
            raise HTTPException(404, "Unknown PC")
        return pc

    async def call(
        pc: config.PC, method: str, path: str, body: Any = None, timeout: httpx.Timeout = FAST, auth: bool = True
    ) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {pc.token}"} if auth else {}
        try:
            r = await app.state.http.request(
                method, f"{pc.url}/api/v1{path}", json=body, headers=headers, timeout=timeout
            )
        except httpx.TimeoutException:
            return 504, {"ok": False, "message": f"{pc.name} took too long to answer."}
        except httpx.HTTPError:
            return 502, {"ok": False, "message": f"Can't reach {pc.name}. Is it on and connected to Tailscale?"}
        if r.status_code == 401:
            return 502, {
                "ok": False,
                "message": f"{pc.name} rejected the token. Check {pc.name}'s token in the app settings.",
            }
        try:
            data = r.json()
        except ValueError:
            return 502, {"ok": False, "message": f"{pc.name} sent back something unexpected."}
        if r.status_code >= 400:
            return r.status_code, {"ok": False, "message": f"{pc.name}: {agent_error(data)}"}
        return 200, data

    def reply(result: tuple[int, Any]) -> JSONResponse:
        return JSONResponse(result[1], status_code=result[0])

    # ---- page ----
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- API for the page ----
    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/pcs")
    def list_pcs():
        return {
            "pcs": [{"id": p.id, "name": p.name, "can_wake": bool(p.mac)} for p in settings.pcs],
            "problems": settings.problems,
        }

    @app.get("/api/pcs/{pc_id}/overview")
    async def overview(pc_id: str):
        """Online dot + status in one round trip. Never errors: offline is a normal answer."""
        pc = get_pc(pc_id)
        code, ping = await call(pc, "GET", "/ping", auth=False)
        if code != 200:
            return {"online": False, "message": ping.get("message"), "status": None}
        code, status = await call(pc, "GET", "/status")
        if code != 200:
            return {"online": True, "message": status.get("message"), "status": None, "version": ping.get("version")}
        return {"online": True, "message": None, "status": status, "version": ping.get("version")}

    @app.post("/api/pcs/{pc_id}/display")
    async def display(pc_id: str, req: DisplayReq):
        return reply(await call(get_pc(pc_id), "POST", "/display", req.model_dump()))

    def outdated(pc: config.PC, what: str) -> JSONResponse:
        return JSONResponse(
            {
                "ok": False,
                "message": f"{pc.name}'s agent is out of date. Re-run the install line on {pc.name} to get {what}.",
            },
            status_code=502,
        )

    @app.post("/api/pcs/{pc_id}/display/timer")
    async def display_timer(pc_id: str, req: TimerReq):
        pc = get_pc(pc_id)
        code, data = await call(pc, "POST", "/display/timer", req.model_dump())
        return outdated(pc, "the screens-off timer") if code == 404 else reply((code, data))

    @app.get("/api/pcs/{pc_id}/blockers")
    async def blockers(pc_id: str):
        return reply(await call(get_pc(pc_id), "GET", "/blockers"))

    @app.post("/api/pcs/{pc_id}/blockers/act")
    async def blockers_act(pc_id: str, req: BlockerActReq):
        pc = get_pc(pc_id)
        code, data = await call(pc, "POST", "/blockers/act", req.model_dump(), timeout=SLOW)
        return outdated(pc, "the Close buttons") if code == 404 else reply((code, data))

    @app.post("/api/pcs/{pc_id}/power")
    async def power(pc_id: str, req: PowerReq):
        if not req.confirm:
            return JSONResponse({"ok": False, "message": "Not confirmed, so nothing happened."}, status_code=400)
        return reply(await call(get_pc(pc_id), "POST", "/power", req.model_dump()))

    @app.post("/api/pcs/{pc_id}/wake")
    async def wake(pc_id: str):
        pc = get_pc(pc_id)
        if not pc.mac:
            return JSONResponse(
                {"ok": False, "message": f"Wake isn't set up for {pc.name} (no PC_MAC setting)."}, status_code=400
            )
        try:
            sent = await asyncio.to_thread(wol_send, pc.mac, pc.wol_broadcast)
        except OSError as e:
            log.warning("wake %s failed: %s", pc.name, e)
            return JSONResponse({"ok": False, "message": f"Couldn't send the wake signal: {e}"}, status_code=500)
        log.info("wake packet for %s (%s) sent to %s", pc.name, pc.mac, ", ".join(sent))
        return {"ok": True, "message": f"Wake signal sent. {pc.name} usually shows up in 30 to 60 seconds."}

    @app.get("/api/pcs/{pc_id}/rc")
    async def rc_info(pc_id: str):
        pc = get_pc(pc_id)
        (fc, folders), (sc, sessions) = await asyncio.gather(
            call(pc, "GET", "/rc/folders"), call(pc, "GET", "/rc/sessions")
        )
        if fc != 200:
            return reply((fc, folders))
        return {"folders": folders.get("folders", []), "sessions": sessions.get("sessions", []) if sc == 200 else []}

    @app.post("/api/pcs/{pc_id}/rc/start")
    async def rc_start(pc_id: str, req: RcStartReq):
        return reply(await call(get_pc(pc_id), "POST", "/rc/start", req.model_dump(), timeout=SLOW))

    @app.post("/api/pcs/{pc_id}/rc/stop")
    async def rc_stop(pc_id: str, req: RcStopReq):
        return reply(await call(get_pc(pc_id), "POST", "/rc/stop", req.model_dump()))

    # ---- start/stop apps (ComfyUI, Kobold, Lumiverse...) ----
    async def app_action(pc_id: str, action: str, req: AppReq):
        pc = get_pc(pc_id)
        code, data = await call(pc, "POST", f"/apps/{action}", req.model_dump(), timeout=SLOW)
        if code == 404:  # agent from before this feature
            return JSONResponse(
                {
                    "ok": False,
                    "message": f"{pc.name}'s agent is out of date. Re-run the install line on "
                    f"{pc.name} to get Start/Stop buttons.",
                },
                status_code=502,
            )
        return reply((code, data))

    @app.post("/api/pcs/{pc_id}/apps/start")
    async def app_start(pc_id: str, req: AppReq):
        return await app_action(pc_id, "start", req)

    @app.post("/api/pcs/{pc_id}/apps/stop")
    async def app_stop(pc_id: str, req: AppReq):
        return await app_action(pc_id, "stop", req)

    # ---- ComfyUI: generate images ----
    @app.get("/api/pcs/{pc_id}/comfy")
    async def comfy_info(pc_id: str):
        pc = get_pc(pc_id)
        code, data = await call(pc, "GET", "/comfy/workflows")
        if code == 404:  # agent from before this feature
            return JSONResponse(
                {
                    "ok": False,
                    "message": f"{pc.name}'s agent is out of date. Re-run the install line on "
                    f"{pc.name} to add image generation.",
                },
                status_code=502,
            )
        return reply((code, data))

    @app.post("/api/pcs/{pc_id}/comfy/generate")
    async def comfy_generate(pc_id: str, req: ComfyGenerateReq):
        return reply(await call(get_pc(pc_id), "POST", "/comfy/generate", req.model_dump(), timeout=SLOW))

    @app.get("/api/pcs/{pc_id}/comfy/jobs/{prompt_id}")
    async def comfy_job(pc_id: str, prompt_id: str):
        return reply(await call(get_pc(pc_id), "GET", f"/comfy/jobs/{quote(prompt_id, safe='')}"))

    @app.post("/api/pcs/{pc_id}/comfy/cancel")
    async def comfy_cancel(pc_id: str, req: ComfyCancelReq):
        return reply(await call(get_pc(pc_id), "POST", "/comfy/cancel", req.model_dump()))

    # ---- ComfyUI: Claude mode (Claude Code on the PC writes the prompt / builds the workflow) ----
    @app.post("/api/pcs/{pc_id}/comfy/claude")
    async def comfy_claude(pc_id: str, req: ClaudeGenReq):
        pc = get_pc(pc_id)
        code, data = await call(pc, "POST", "/comfy/claude", req.model_dump())
        if code in (404, 405):  # agent from before Claude mode
            return JSONResponse(
                {
                    "ok": False,
                    "message": f"{pc.name}'s agent is out of date. Re-run the install line on {pc.name} "
                    "to get Claude mode.",
                },
                status_code=502,
            )
        return reply((code, data))

    @app.get("/api/pcs/{pc_id}/comfy/claude/{job_id}")
    async def comfy_claude_job(pc_id: str, job_id: str):
        return reply(await call(get_pc(pc_id), "GET", f"/comfy/claude/{quote(job_id, safe='')}"))

    @app.post("/api/pcs/{pc_id}/comfy/claude/cancel")
    async def comfy_claude_cancel(pc_id: str, req: ClaudeCancelReq):
        return reply(await call(get_pc(pc_id), "POST", "/comfy/claude/cancel", req.model_dump()))

    @app.get("/api/pcs/{pc_id}/comfy/image")
    async def comfy_image(pc_id: str, filename: str, subfolder: str = "", type: str = "output", download: bool = False):
        pc = get_pc(pc_id)
        try:
            r = await app.state.http.get(
                f"{pc.url}/api/v1/comfy/image",
                params={"filename": filename, "subfolder": subfolder, "type": type},
                headers={"Authorization": f"Bearer {pc.token}"},
                timeout=IMAGE_TIMEOUT,
            )
        except httpx.HTTPError:
            return JSONResponse({"ok": False, "message": f"Can't reach {pc.name}."}, status_code=502)
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if r.status_code != 200 or ctype not in SAFE_IMAGE_TYPES:
            return JSONResponse({"ok": False, "message": "Couldn't load the image."}, status_code=502)
        headers = {}
        if download:
            safe = "".join(ch for ch in filename if ch.isalnum() or ch in "._-") or "image.png"
            headers["Content-Disposition"] = f'attachment; filename="{safe}"'
        return Response(r.content, media_type=ctype, headers=headers)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # don't log every 20 s status poll
    settings = config.load()
    for p in settings.problems:
        log.warning(p)
    log.info(
        "PC Command Center page %s on port %d for: %s",
        __version__,
        settings.port,
        ", ".join(p.name for p in settings.pcs) or "(no PCs)",
    )
    uvicorn.run(create_app(settings), host="0.0.0.0", port=settings.port, log_level="info", proxy_headers=False)


if __name__ == "__main__":
    main()
