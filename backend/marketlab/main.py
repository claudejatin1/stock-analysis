"""The web application and its command line: `python -m marketlab.main [--demo] [--host H] [--port P]`."""

from __future__ import annotations

import argparse
import hmac
import logging
import secrets
import sys
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocketClose

from . import __version__
from .api import data, lab, market, system, trade, ws
from .broker.base import Broker
from .broker.groww import redact
from .config import Settings, get_settings
from .core import Core
from .errors import MarketLabError

log = logging.getLogger("marketlab")
COOKIE = "marketlab_session"
SESSION_SECONDS = 7 * 86400
LOCAL = {"127.0.0.1", "localhost", "::1"}
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self' ws: wss:; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'self'"
)  # 'unsafe-eval' is what the Pine Script engine needs to run the scripts typed into it


class Guard:
    """Host and origin checks for every request (so no other website can drive this server from a browser), and the
    optional app password."""

    OPEN = {"/api/health", "/api/session", "/api/login"}

    def __init__(self, app, settings: Settings):
        self.app = app
        self.password = settings.app_password.get_secret_value() if settings.app_password else None
        self.hosts = {h.strip().lower() for h in settings.allowed_hosts.split(",") if h.strip()}
        self.sessions: dict[str, float] = {}
        self.failures: list[float] = []

    def signed_in(self, conn: HTTPConnection) -> bool:
        return not self.password or self.sessions.get(conn.cookies.get(COOKIE, ""), 0) > time.time()

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        scope.setdefault("state", {})["guard"] = self
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        name = (urlsplit(f"//{host}").hostname or "").lower()
        origin = headers.get("origin")
        problem = None
        if "*" not in self.hosts and name not in self.hosts and f"[{name}]" not in self.hosts:
            problem = (400, "This server does not answer to that host name. Add it to MARKETLAB_ALLOWED_HOSTS.")
        elif origin and urlsplit(origin).netloc.lower() != host.lower():
            if scope["type"] == "websocket" or scope["method"] not in ("GET", "HEAD"):
                problem = (403, "Requests from other sites are not allowed.")
        elif scope["path"].startswith("/api") and scope["path"] not in self.OPEN and not self.signed_in(HTTPConnection(scope)):
            problem = (401, "Sign in first.")
        if not problem:

            async def secured(message):
                if message["type"] == "http.response.start":
                    message["headers"] = [
                        *message["headers"], (b"content-security-policy", CSP.encode()), (b"x-content-type-options", b"nosniff"),
                        (b"referrer-policy", b"no-referrer"),
                    ]  # fmt: skip
                await send(message)

            return await self.app(scope, receive, secured if scope["type"] == "http" else send)
        if scope["type"] == "websocket":
            return await WebSocketClose(4401 if problem[0] == 401 else 4403)(scope, receive, send)
        body = {"error": {"code": "refused" if problem[0] != 401 else "sign_in", "message": problem[1]}}
        return await JSONResponse(body, problem[0])(scope, receive, send)


entry = APIRouter()


class Password(BaseModel):
    password: str


@entry.get("/health")
def health():
    return {"ok": True, "version": __version__}


@entry.get("/session")
def session(request: Request):
    g: Guard = request.state.guard
    return {"password_required": bool(g.password), "signed_in": g.signed_in(request)}


@entry.post("/login")
def login(body: Password, request: Request):
    g: Guard = request.state.guard
    now = time.time()
    g.failures = [t for t in g.failures if now - t < 300]
    if len(g.failures) >= 10:
        return _error(429, "rate_limited", "Too many wrong passwords. Wait five minutes.")
    if not g.password or not hmac.compare_digest(body.password.encode(), g.password.encode()):
        g.failures.append(now)
        return _error(401, "sign_in", "That password is not right.")
    token = secrets.token_urlsafe(32)
    g.sessions = {k: v for k, v in g.sessions.items() if v > now} | {token: now + SESSION_SECONDS}
    r = JSONResponse({"signed_in": True})
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    r.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict", secure=https)
    return r


@entry.post("/logout")
def logout(request: Request):
    request.state.guard.sessions.pop(request.cookies.get(COOKIE, ""), None)
    r = JSONResponse({"signed_in": False})
    r.delete_cookie(COOKIE)
    return r


def _error(status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": details or {}}}, status)


def _validation_text(errors: list[dict]) -> str:
    out = []
    for e in errors[:3]:
        where = " ".join(str(p) for p in e["loc"] if p not in ("body", "query") and not isinstance(p, int))
        out.append(f"{where.replace('_', ' ')}: {e['msg'].removeprefix('Value error, ')}".strip(": "))
    return ". ".join(out).capitalize() + "."


def create_app(settings: Settings | None = None, broker: Broker | None = None, force_demo: bool = False) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.core = Core(settings, broker, force_demo)
        await app.state.core.rt.start()
        log.info("MarketLab is ready. Open http://%s:%s in your browser. Ctrl+C stops it.", settings.host.replace("0.0.0.0", "127.0.0.1"), settings.port)
        yield
        await app.state.core.close()

    app = FastAPI(title="MarketLab", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.add_middleware(GZipMiddleware, minimum_size=2000, compresslevel=4)
    app.add_middleware(Guard, settings=settings)

    @app.exception_handler(MarketLabError)
    async def known(_, e: MarketLabError):
        return _error(e.status, e.code, e.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, e: RequestValidationError):
        return _error(422, "invalid", _validation_text(e.errors()))

    @app.exception_handler(ValidationError)
    async def invalid_model(_, e: ValidationError):
        return _error(422, "invalid", _validation_text(e.errors()))

    @app.exception_handler(Exception)
    async def crash(request: Request, e: Exception):
        log.exception("%s %s failed", request.method, request.url.path)
        return _error(500, "internal", "Something went wrong in the server. The details are in its log.")

    for r in (entry, system.router, market.router, data.router, lab.router, trade.router, ws.router):
        app.include_router(r, prefix="/api")

    if (settings.frontend_dir / "index.html").exists():
        app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True))
    else:

        @app.get("/")
        def missing():
            return HTMLResponse("<h1>MarketLab</h1><p>The interface is not built. Run <code>npm install && npm run build</code> in <code>frontend/</code>.</p>")

    return app


class _Redact(logging.Filter):
    """Last line of defence: nothing that looks like a token reaches the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = redact(record.getMessage()), ()
        return True


def main() -> None:
    import uvicorn

    s = get_settings()
    p = argparse.ArgumentParser(prog="marketlab")
    p.add_argument("--demo", action="store_true", help="start with simulated sample data")
    p.add_argument("--host", default=s.host)
    p.add_argument("--port", type=int, default=s.port)
    a = p.parse_args()
    if a.host not in LOCAL and not s.app_password:
        sys.exit("Refusing to listen beyond this machine without MARKETLAB_APP_PASSWORD: anyone who can reach the port could read your Groww account.")
    s = s.model_copy(update={"host": a.host, "port": a.port})
    logging.basicConfig(level=s.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(_Redact())
    app = create_app(s, force_demo=a.demo)
    log.info("Starting MarketLab %s", __version__)
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning", proxy_headers=False)


if __name__ == "__main__":
    main()
