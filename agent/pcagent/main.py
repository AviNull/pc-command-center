"""HTTP API. Run with:  python -m pcagent.main"""

from __future__ import annotations

import hmac
import logging
import socket
import subprocess
import threading
import time
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import __version__, apps, blockers, claude_gen, claude_rc, comfy, config, display, power, status

log = logging.getLogger("pcagent")


class DisplayReq(BaseModel):
    state: Literal["on", "off"]


class TimerReq(BaseModel):
    minutes: float | None = Field(default=None, gt=0, le=display.MAX_TIMER_MIN)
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
    seed: int | None = Field(default=None, ge=0, le=comfy.MAX_SEED)


PROMPT_ID = r"^[A-Za-z0-9-]{1,100}$"  # ComfyUI job ids are UUIDs


class ComfyCancelReq(BaseModel):
    prompt_id: str = Field(pattern=PROMPT_ID)


class ClaudeGenReq(BaseModel):
    idea: str = Field(min_length=1, max_length=4000)
    workflow: str = Field(default="", max_length=200)  # "" = Claude picks, "__new__" = build a new one
    generate: bool = True


JOB_ID = r"^[a-f0-9]{1,40}$"


class ClaudeCancelReq(BaseModel):
    id: str = Field(pattern=JOB_ID)


class AppReq(BaseModel):
    app: str = Field(max_length=64)


def create_app(cfg: config.Config, comfy_client: comfy.Comfy | None = None, claude_runner=None) -> FastAPI:
    app = FastAPI(title="PC Command Center agent", version=__version__)
    # One app start/stop at a time. Two quick taps (Start ComfyUI, then Start Kobold) must not both
    # "stop the other one, then start" at once and end up with both on the graphics card.
    app_lock = threading.Lock()
    cui = comfy_client or comfy.Comfy(cfg.comfy_url, cfg.comfy_workflows)
    gen = claude_gen.ClaudeGen(cui, cfg.claude_path, cfg.claude_model, runner=claude_runner)
    off_timer = display.OffTimer()
    app.state.off_timer = off_timer

    @app.exception_handler(comfy.ComfyError)
    async def comfy_error(_request, exc: comfy.ComfyError):
        return JSONResponse({"ok": False, "detail": str(exc), "message": str(exc)}, status_code=400)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # A bug or an odd PC state: log the details here, give the phone a plain sentence.
        log.exception("%s %s failed", request.method, request.url.path)
        msg = "Something went wrong on this PC. The details are in its log (journalctl --user -u pc-agent)."
        return JSONResponse({"ok": False, "detail": msg, "message": msg}, status_code=500)

    def auth(authorization: str = Header(default="")) -> None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), cfg.token.encode()):
            raise HTTPException(status_code=401, detail="bad or missing token")

    @app.get("/api/v1/ping")
    def ping():
        """No token needed: lets the control page show online/offline."""
        return {"ok": True, "hostname": socket.gethostname(), "version": __version__}

    @app.get("/api/v1/status", dependencies=[Depends(auth)])
    async def get_status():
        s = await run_in_threadpool(status.get_status, cfg.services)
        s["screens"] = await run_in_threadpool(display.get_screen_state)
        s["screens"]["timer"] = off_timer.info()
        return s

    @app.get("/api/v1/display", dependencies=[Depends(auth)])
    async def get_display():
        d = await run_in_threadpool(display.get_screen_state)
        return {**d, "timer": off_timer.info()}

    @app.post("/api/v1/display", dependencies=[Depends(auth)])
    async def set_display(req: DisplayReq):
        r = await run_in_threadpool(display.set_displays, req.state)
        display.forget_screen_state()
        return r

    @app.post("/api/v1/display/timer", dependencies=[Depends(auth)])
    def display_timer(req: TimerReq):
        if req.cancel:
            return off_timer.cancel()
        if req.minutes is None:
            return {"ok": False, "message": "Say how many minutes, or cancel.", **off_timer.info()}
        return off_timer.start(req.minutes)

    @app.get("/api/v1/blockers", dependencies=[Depends(auth)])
    async def get_blockers():
        return await run_in_threadpool(blockers.get_blockers)

    @app.post("/api/v1/blockers/act", dependencies=[Depends(auth)])
    async def blockers_act(req: BlockerActReq):
        return await run_in_threadpool(blockers.act, req.key, req.action)

    @app.post("/api/v1/power", dependencies=[Depends(auth)])
    def do_power(req: PowerReq):
        return power.power(req.action, req.confirm, cfg.allow_power)

    @app.get("/api/v1/rc/folders", dependencies=[Depends(auth)])
    def rc_folders():
        return {"folders": claude_rc.list_folders(cfg.rc_roots, cfg.rc_folders)}

    @app.get("/api/v1/rc/sessions", dependencies=[Depends(auth)])
    async def rc_sessions():
        return {"sessions": await run_in_threadpool(claude_rc.list_sessions)}

    @app.post("/api/v1/rc/start", dependencies=[Depends(auth)])
    async def rc_start(req: RcStartReq):
        return await run_in_threadpool(
            claude_rc.start_session, req.folder, cfg.rc_roots, cfg.rc_folders, cfg.claude_path
        )

    @app.post("/api/v1/rc/stop", dependencies=[Depends(auth)])
    async def rc_stop(req: RcStopReq):
        return await run_in_threadpool(claude_rc.stop_session, req.session)

    @app.get("/api/v1/apps", dependencies=[Depends(auth)])
    async def apps_list():
        return {"apps": await run_in_threadpool(apps.inspect, cfg.services)}

    @app.post("/api/v1/apps/start", dependencies=[Depends(auth)])
    async def apps_start(req: AppReq):
        def go():
            with app_lock:
                return apps.start(cfg.services, req.app)

        return await run_in_threadpool(go)

    @app.post("/api/v1/apps/stop", dependencies=[Depends(auth)])
    async def apps_stop(req: AppReq):
        def go():
            with app_lock:
                return apps.stop(cfg.services, req.app)

        return await run_in_threadpool(go)

    @app.get("/api/v1/comfy/workflows", dependencies=[Depends(auth)])
    async def comfy_workflows():
        return await run_in_threadpool(cui.info)

    @app.post("/api/v1/comfy/generate", dependencies=[Depends(auth)])
    async def comfy_generate(req: ComfyGenerateReq):
        return await run_in_threadpool(
            cui.generate, req.workflow, req.prompt, req.negative, req.width, req.height, req.seed
        )

    @app.get("/api/v1/comfy/jobs/{prompt_id}", dependencies=[Depends(auth)])
    async def comfy_job(prompt_id: str = Path(pattern=PROMPT_ID)):
        return await run_in_threadpool(cui.job, prompt_id)

    @app.post("/api/v1/comfy/cancel", dependencies=[Depends(auth)])
    async def comfy_cancel(req: ComfyCancelReq):
        return await run_in_threadpool(cui.cancel, req.prompt_id)

    @app.post("/api/v1/comfy/claude", dependencies=[Depends(auth)])
    def comfy_claude(req: ClaudeGenReq):
        return gen.start(req.idea, req.workflow, req.generate)

    @app.get("/api/v1/comfy/claude/{job_id}", dependencies=[Depends(auth)])
    def comfy_claude_job(job_id: str = Path(pattern=JOB_ID)):
        return gen.get(job_id)

    @app.post("/api/v1/comfy/claude/cancel", dependencies=[Depends(auth)])
    def comfy_claude_cancel(req: ClaudeCancelReq):
        return gen.cancel(req.id)

    @app.get("/api/v1/comfy/image", dependencies=[Depends(auth)])
    async def comfy_image(filename: str, subfolder: str = "", type: str = Query("output")):
        data, ctype = await run_in_threadpool(cui.image, filename, subfolder, type)
        return Response(data, media_type=ctype)

    return app


def tailscale_ip() -> str | None:
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    ip = out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else ""
    return ip or None


def resolve_bind(bind: str) -> str:
    if bind != "tailscale":
        return bind
    # Tailscale may come up after us at boot: wait for it instead of exposing the API elsewhere.
    while True:
        ip = tailscale_ip()
        if ip:
            return ip
        log.warning("Tailscale has no IP yet; retrying in 5s")
        time.sleep(5)


def watch_apps(cfg: config.Config, every: float = 60) -> None:
    """Look for running apps once a minute so the agent learns how you start them,
    even when the phone page isn't open."""

    def loop():
        while True:
            try:
                apps.inspect(cfg.services)
            except Exception:
                log.exception("app check failed")
            time.sleep(every)

    threading.Thread(target=loop, name="app-watch", daemon=True).start()


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = config.load()
    host = resolve_bind(cfg.bind)
    watch_apps(cfg)
    log.info("PC agent %s listening on http://%s:%d", __version__, host, cfg.port)
    uvicorn.run(create_app(cfg), host=host, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
