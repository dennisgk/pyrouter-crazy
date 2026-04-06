from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from pathlib import Path
import secrets
import time
from typing import Any

import aiohttp
import aiohttp_jinja2
import jinja2
from aiohttp import WSMsgType, web

from auth import PamAuthenticator
from config import AppConfig, PortsConfig, load_config
from inject import build_injection_snippet, inject_html
from proxy import ProxyService
from sessions import SessionData, SessionStore
from tracking import DisconnectTracker


LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
NAV_PIN_SECONDS = 5.0


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)


def login_url() -> str:
    return "/X-My-Backend/def/login"


def home_url() -> str:
    return "/X-My-Backend/def/home"


def _public_path(path: str) -> bool:
    if path == login_url():
        return True
    if path.startswith("/X-My-Backend/def/static/"):
        return True
    if path in {"/favicon.ico", "/healthz"}:
        return True
    return False


def _is_ws_request(request: web.Request) -> bool:
    return request.headers.get("Upgrade", "").lower() == "websocket"


def _parse_prefixed_backend_path(path: str) -> tuple[str, str] | None:
    prefix = "/X-My-Backend/"
    if not path.startswith(prefix):
        return None
    tail = path[len(prefix) :]
    if not tail:
        return None
    parts = tail.split("/", 1)
    backend_id = parts[0].strip()
    if not backend_id:
        return None
    rest = "/" + parts[1] if len(parts) > 1 else "/"
    return backend_id, rest


def get_session(request: web.Request) -> SessionData:
    return request["session"]


def app_config(request: web.Request) -> AppConfig:
    return request.app["config"]


def ports_config(request: web.Request) -> PortsConfig:
    return request.app["ports"]


def disconnect_tracker(request: web.Request) -> DisconnectTracker:
    return request.app["tracker"]


def session_store(request: web.Request) -> SessionStore:
    return request.app["sessions"]


def proxy_service(request: web.Request) -> ProxyService:
    return request.app["proxy"]


@web.middleware
async def session_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    cfg = app_config(request)
    store = session_store(request)

    sid = request.cookies.get(cfg.session_cookie_name)
    session = store.get(sid)
    if session is None:
        session = store.create()

    request["session"] = session

    try:
        response = await handler(request)
    except web.HTTPException as ex:
        response = ex

    active_session = request.get("session")
    if active_session:
        response.set_cookie(
            cfg.session_cookie_name,
            active_session.sid,
            httponly=True,
            secure=cfg.session_secure_cookie,
            samesite=cfg.session_samesite,
            max_age=cfg.session_ttl_seconds,
            path="/",
        )
    return response


@web.middleware
async def auth_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    if _public_path(request.path):
        return await handler(request)

    session = get_session(request)
    if session.username:
        return await handler(request)

    raise web.HTTPFound(login_url())


@aiohttp_jinja2.template("login.html")
async def login_get(request: web.Request) -> dict[str, Any]:
    session = get_session(request)
    return {
        "csrf_token": session.csrf_token,
        "error": None,
    }


@aiohttp_jinja2.template("login.html")
async def login_post(request: web.Request) -> dict[str, Any] | web.StreamResponse:
    logger = logging.getLogger("pyrouter.auth")
    session = get_session(request)

    form = await request.post()
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    csrf_token = str(form.get("csrf_token", ""))

    if not username or not password:
        return {"csrf_token": session.csrf_token, "error": "Username and password are required."}

    if csrf_token != session.csrf_token:
        return {"csrf_token": session.csrf_token, "error": "Invalid CSRF token."}

    client_ip = request.remote or "unknown"
    try:
        ok = request.app["auth"].authenticate(username, password)
    except Exception:
        logger.exception("PAM auth failed with internal error user=%s ip=%s", username, client_ip)
        return {"csrf_token": session.csrf_token, "error": "Authentication backend error."}

    if not ok:
        logger.warning("Login failed user=%s ip=%s", username, client_ip)
        return {"csrf_token": session.csrf_token, "error": "Invalid credentials."}

    logger.info("Login success user=%s ip=%s", username, client_ip)
    session.username = username
    session.csrf_token = secrets.token_urlsafe(24)
    return web.HTTPFound(home_url())


async def logout(request: web.Request) -> web.StreamResponse:
    store = session_store(request)
    old = get_session(request)
    store.destroy(old.sid)
    request["session"] = store.create()
    return web.HTTPFound(login_url())


async def home(request: web.Request) -> web.StreamResponse:
    all_ports = dict(ports_config(request).get_ports())
    backend_items = sorted((k, v) for k, v in all_ports.items() if k != "def")
    ctx = {
        "username": get_session(request).username,
        "backends": backend_items,
        "disconnect_window_seconds": app_config(request).disconnect_window_seconds,
    }
    env = aiohttp_jinja2.get_env(request.app)
    html = env.get_template("home.html").render(**ctx)
    available_backends = [backend for backend, _port in backend_items]
    session = get_session(request)
    initial_backend = session.last_backend_hint or (available_backends[0] if available_backends else "def")
    snippet = build_injection_snippet(
        username=session.username or "",
        current_backend=initial_backend,
        available_backends=available_backends,
    )
    return web.Response(text=inject_html(html, snippet), content_type="text/html")


async def def_root(request: web.Request) -> web.StreamResponse:
    session = get_session(request)
    if session.username:
        raise web.HTTPFound(home_url())
    raise web.HTTPFound(login_url())


async def health(request: web.Request) -> web.StreamResponse:
    return web.json_response({"status": "ok"})


async def tracker_ws(request: web.Request) -> web.StreamResponse:
    logger = logging.getLogger("pyrouter.tracker")
    session = get_session(request)
    username = session.username or ""
    sid = session.sid

    ws = web.WebSocketResponse(autoping=True)
    await ws.prepare(request)

    current_backend: str | None = None
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                payload = json.loads(msg.data)
            except json.JSONDecodeError:
                continue

            backend_id = str(payload.get("backend_id", "")).strip()
            if not backend_id:
                continue

            if backend_id == "def":
                current_backend = None
                session.last_backend_hint = None
                session.nav_backend_pin = None
                session.nav_backend_pin_expires_at = 0.0
                continue

            known_port = ports_config(request).get_port(backend_id)
            if known_port is None:
                continue

            current_backend = backend_id
            session.last_backend_hint = backend_id
    finally:
        if username and sid and current_backend:
            disconnect_tracker(request).add_disconnect(username=username, sid=sid, backend_id=current_backend)
            logger.info("Tracker disconnect stored user=%s sid=%s backend=%s", username, sid, current_backend)
        elif username and sid and session.last_backend_hint:
            disconnect_tracker(request).add_disconnect(
                username=username,
                sid=sid,
                backend_id=session.last_backend_hint,
                reason="tracker-disconnect-last-hint",
            )
            logger.info(
                "Tracker disconnect stored from last hint user=%s sid=%s backend=%s",
                username,
                sid,
                session.last_backend_hint,
            )

    return ws


async def proxy_entry(request: web.Request) -> web.StreamResponse:
    logger = logging.getLogger("pyrouter.route")
    session = get_session(request)
    username = session.username
    if not username:
        raise web.HTTPFound(login_url())

    ports = dict(ports_config(request).get_ports())
    available_backends = sorted([backend for backend in ports if backend != "def"])

    explicit = _parse_prefixed_backend_path(request.path)
    backend_id: str | None = None
    upstream_path: str = request.rel_url.path

    if explicit:
        explicit_backend, explicit_rest = explicit
        if explicit_backend == "def":
            return web.Response(status=404, text="Unknown def route", content_type="text/plain")
        backend_id = explicit_backend
        session.last_backend_hint = backend_id
        session.nav_backend_pin = backend_id
        session.nav_backend_pin_expires_at = time.time() + NAV_PIN_SECONDS
        upstream_path = explicit_rest
        logger.info("Routing by explicit backend path backend=%s path=%s", backend_id, request.path)
    else:
        header_backend = request.headers.get("X-My-Backend", "").strip()
        if header_backend:
            backend_id = header_backend
            session.last_backend_hint = backend_id
            session.nav_backend_pin = backend_id
            session.nav_backend_pin_expires_at = time.time() + NAV_PIN_SECONDS
            logger.info("Routing by explicit header backend=%s path=%s", backend_id, request.path)
        else:
            record = disconnect_tracker(request).consume_latest_for_session(username=username, sid=session.sid)
            if record:
                backend_id = record.backend_id
                session.last_backend_hint = backend_id
                session.nav_backend_pin = backend_id
                session.nav_backend_pin_expires_at = time.time() + NAV_PIN_SECONDS
                age = time.time() - record.disconnected_at
                logger.info(
                    "Routing by consumed disconnect event user=%s sid=%s backend=%s age=%.3f",
                    username,
                    session.sid,
                    backend_id,
                    age,
                )
            else:
                now = time.time()
                candidate: str | None = None
                if session.nav_backend_pin and session.nav_backend_pin_expires_at > now:
                    candidate = session.nav_backend_pin
                    logger.info(
                        "Routing by session nav pin user=%s sid=%s backend=%s path=%s method=%s",
                        username,
                        session.sid,
                        candidate,
                        request.path,
                        request.method,
                    )
                elif session.last_backend_hint:
                    candidate = session.last_backend_hint
                    logger.info(
                        "Routing by session last_backend_hint user=%s sid=%s backend=%s path=%s method=%s",
                        username,
                        session.sid,
                        candidate,
                        request.path,
                        request.method,
                    )
                elif len(available_backends) == 1:
                    candidate = available_backends[0]
                    logger.info(
                        "Routing by single-backend fallback user=%s sid=%s backend=%s path=%s method=%s",
                        username,
                        session.sid,
                        candidate,
                        request.path,
                        request.method,
                    )

                if candidate and candidate in ports and candidate != "def":
                    backend_id = candidate
                    session.nav_backend_pin = candidate
                    session.nav_backend_pin_expires_at = now + NAV_PIN_SECONDS
                else:
                    session.nav_backend_pin = None
                    session.nav_backend_pin_expires_at = 0.0

                if not backend_id and request.method in {"GET", "HEAD"}:
                    raise web.HTTPFound(home_url())
                if not backend_id:
                    logger.warning(
                        "Rejecting request without backend routing user=%s sid=%s path=%s method=%s",
                        username,
                        session.sid,
                        request.path,
                        request.method,
                    )
                    return web.Response(
                        status=400,
                        content_type="text/plain",
                        text="No backend selected. Use injected UI/fetch headers or reconnect tracker websocket.",
                    )

    if not backend_id:
        raise web.HTTPFound(home_url())

    if backend_id not in ports:
        return web.Response(status=404, content_type="text/plain", text=f"Unknown backend '{backend_id}'")

    if backend_id == "def":
        raise web.HTTPFound(home_url())

    backend_port = ports[backend_id]
    session.last_backend_hint = backend_id

    if _is_ws_request(request):
        return await proxy_service(request).proxy_websocket(
            request,
            backend_id=backend_id,
            backend_port=backend_port,
            upstream_path=upstream_path,
            username=username,
        )

    return await proxy_service(request).proxy_http(
        request,
        backend_id=backend_id,
        backend_port=backend_port,
        upstream_path=upstream_path,
        username=username,
        available_backends=available_backends,
    )


async def cleanup_worker(app: web.Application) -> None:
    cfg = app["config"]
    logger = logging.getLogger("pyrouter.cleanup")
    try:
        while True:
            app["sessions"].cleanup_expired()
            app["tracker"].cleanup()
            await asyncio.sleep(cfg.cleanup_interval_seconds)
    except asyncio.CancelledError:
        logger.info("Cleanup worker stopped")
        raise


async def start_background(app: web.Application) -> None:
    app["cleanup_task"] = asyncio.create_task(cleanup_worker(app))


async def stop_background(app: web.Application) -> None:
    task: asyncio.Task[Any] | None = app.get("cleanup_task")
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def create_http_client(app: web.Application) -> None:
    timeout = aiohttp.ClientTimeout(total=app["config"].upstream_timeout_seconds)
    app["http_client"] = aiohttp.ClientSession(timeout=timeout)
    app["proxy"] = ProxyService(app["http_client"], app["config"].upstream_timeout_seconds)


async def close_http_client(app: web.Application) -> None:
    client: aiohttp.ClientSession | None = app.get("http_client")
    if client:
        await client.close()


def create_app() -> web.Application:
    cfg = load_config()

    app = web.Application(middlewares=[session_middleware, auth_middleware], client_max_size=cfg.max_upload_size)
    app["config"] = cfg
    app["ports"] = PortsConfig(cfg.ports_file)
    app["sessions"] = SessionStore(cfg.session_ttl_seconds)
    app["tracker"] = DisconnectTracker(cfg.disconnect_window_seconds)
    app["auth"] = PamAuthenticator()

    templates_dir = Path(__file__).parent / "templates"
    aiohttp_jinja2.setup(app, loader=jinja2.FileSystemLoader(str(templates_dir)), autoescape=True)

    static_dir = Path(__file__).parent / "static"

    app.router.add_get("/X-My-Backend/def", def_root)
    app.router.add_get("/X-My-Backend/def/", def_root)
    app.router.add_get(login_url(), login_get)
    app.router.add_post(login_url(), login_post)
    app.router.add_get(home_url(), home)
    app.router.add_get("/X-My-Backend/def/logout", logout)
    app.router.add_post("/X-My-Backend/def/logout", logout)
    app.router.add_get("/X-My-Backend/def/tracker-ws", tracker_ws)
    app.router.add_get("/healthz", health)
    app.router.add_static("/X-My-Backend/def/static/", str(static_dir), show_index=False)

    app.router.add_route("*", "/{tail:.*}", proxy_entry)

    app.on_startup.append(create_http_client)
    app.on_startup.append(start_background)
    app.on_cleanup.append(stop_background)
    app.on_cleanup.append(close_http_client)

    return app


def main() -> None:
    setup_logging()
    app = create_app()
    cfg: AppConfig = app["config"]
    web.run_app(app, host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
