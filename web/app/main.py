"""Control page server. The phone only talks to this; this talks to the PC agents.

Agent tokens stay here on the server and never reach the browser.
Run with:  python -m app.main
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, config, wol

log = logging.getLogger("pcpage")
STATIC = Path(__file__).parent / "static"

FAST = httpx.Timeout(8.0, connect=4.0)
SLOW = httpx.Timeout(45.0, connect=4.0)  # rc/start waits up to ~25 s for Claude's link


class DisplayReq(BaseModel):
    state: Literal["on", "off"]

class PowerReq(BaseModel):
    action: Literal["reboot", "shutdown"]
    confirm: bool = False

class RcStartReq(BaseModel):
    folder: str

class RcStopReq(BaseModel):
    session: str


FORBIDDEN_PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>PC Command Center</title>
<body style="font:18px system-ui;background:#0f1115;color:#e8e8ea;padding:2rem;max-width:32rem">
<h2>Open this through Tailscale</h2>
<p>For safety this page only answers on its Tailscale address (the one starting with <b>100.</b>).</p>
<p>Turn Tailscale on, then open the page's <b>https://….ts.net</b> address
(or <b>http://&lt;home-lab Tailscale IP&gt;:{port}</b>).</p>
<p style="color:#9aa">Your address was {ip}.</p>"""


def create_app(settings: config.Settings, transport: httpx.AsyncBaseTransport | None = None,
               wol_send: Callable[[str, str | None], list[str]] = wol.send) -> FastAPI:
    pcs = {pc.id: pc for pc in settings.pcs}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.http = httpx.AsyncClient(transport=transport, timeout=FAST)
        yield
        await app.state.http.aclose()

    app = FastAPI(title="PC Command Center", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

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

    async def call(pc: config.PC, method: str, path: str, body: Any = None,
                   timeout: httpx.Timeout = FAST, auth: bool = True) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {pc.token}"} if auth else {}
        try:
            r = await app.state.http.request(method, f"{pc.url}/api/v1{path}", json=body,
                                             headers=headers, timeout=timeout)
        except httpx.TimeoutException:
            return 504, {"ok": False, "message": f"{pc.name} took too long to answer."}
        except httpx.HTTPError:
            return 502, {"ok": False, "message": f"Can't reach {pc.name}. Is it on and connected to Tailscale?"}
        if r.status_code == 401:
            return 502, {"ok": False, "message": f"{pc.name} rejected the token. Check {pc.name}'s token in the app settings."}
        try:
            data = r.json()
        except ValueError:
            return 502, {"ok": False, "message": f"{pc.name} sent back something unexpected."}
        if r.status_code >= 400:
            msg = data.get("detail") if isinstance(data, dict) else None
            return r.status_code, {"ok": False, "message": f"{pc.name}: {msg or 'request failed'}"}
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
        return {"pcs": [{"id": p.id, "name": p.name, "can_wake": bool(p.mac)} for p in settings.pcs],
                "problems": settings.problems}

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

    @app.get("/api/pcs/{pc_id}/blockers")
    async def blockers(pc_id: str):
        return reply(await call(get_pc(pc_id), "GET", "/blockers"))

    @app.post("/api/pcs/{pc_id}/power")
    async def power(pc_id: str, req: PowerReq):
        if not req.confirm:
            return JSONResponse({"ok": False, "message": "Not confirmed, so nothing happened."}, status_code=400)
        return reply(await call(get_pc(pc_id), "POST", "/power", req.model_dump()))

    @app.post("/api/pcs/{pc_id}/wake")
    async def wake(pc_id: str):
        pc = get_pc(pc_id)
        if not pc.mac:
            return JSONResponse({"ok": False, "message": f"Wake isn't set up for {pc.name} (no PC_MAC setting)."},
                                status_code=400)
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
            call(pc, "GET", "/rc/folders"), call(pc, "GET", "/rc/sessions"))
        if fc != 200:
            return reply((fc, folders))
        return {"folders": folders.get("folders", []),
                "sessions": sessions.get("sessions", []) if sc == 200 else []}

    @app.post("/api/pcs/{pc_id}/rc/start")
    async def rc_start(pc_id: str, req: RcStartReq):
        return reply(await call(get_pc(pc_id), "POST", "/rc/start", req.model_dump(), timeout=SLOW))

    @app.post("/api/pcs/{pc_id}/rc/stop")
    async def rc_stop(pc_id: str, req: RcStopReq):
        return reply(await call(get_pc(pc_id), "POST", "/rc/stop", req.model_dump()))

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # don't log every 20 s status poll
    settings = config.load()
    for p in settings.problems:
        log.warning(p)
    log.info("PC Command Center page %s on port %d for: %s", __version__, settings.port,
             ", ".join(p.name for p in settings.pcs) or "(no PCs)")
    uvicorn.run(create_app(settings), host="0.0.0.0", port=settings.port, log_level="info",
                proxy_headers=False)


if __name__ == "__main__":
    main()
