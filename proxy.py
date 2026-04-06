from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Iterable

from aiohttp import ClientConnectionError, ClientSession, ClientTimeout, WSMessage, WSMsgType, web
from multidict import CIMultiDict
from yarl import URL

from inject import build_injection_snippet, inject_html


LOGGER = logging.getLogger(__name__)

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class ProxyService:
    def __init__(self, client: ClientSession, timeout_seconds: float) -> None:
        self._client = client
        self._timeout = ClientTimeout(total=timeout_seconds)

    @staticmethod
    def _copy_response_headers(headers: Iterable[tuple[bytes, bytes]]) -> CIMultiDict[str]:
        out = CIMultiDict()
        for key_b, value_b in headers:
            key = key_b.decode("latin1")
            value = value_b.decode("latin1")
            if key.lower() in HOP_BY_HOP_HEADERS:
                continue
            out.add(key, value)
        return out

    @staticmethod
    def _build_upstream_headers(request: web.Request, username: str, backend_id: str) -> dict[str, str]:
        headers: dict[str, str] = {}
        for key, value in request.headers.items():
            lk = key.lower()
            if lk in HOP_BY_HOP_HEADERS or lk in {"host", "content-length"}:
                continue
            if lk == "accept-encoding":
                continue
            headers[key] = value

        remote = request.remote or "unknown"
        xff = request.headers.get("X-Forwarded-For")
        headers["X-Forwarded-For"] = f"{xff}, {remote}" if xff else remote
        headers["X-Forwarded-Proto"] = request.scheme
        headers["X-Forwarded-Host"] = request.host
        headers["X-Authenticated-Linux-User"] = username
        headers["X-Forwarded-Backend"] = backend_id
        return headers

    @staticmethod
    def build_upstream_url(port: int, path: str, query_string: str) -> URL:
        base = URL.build(scheme="http", host="127.0.0.1", port=port, path=path)
        if query_string:
            return URL(str(base) + "?" + query_string)
        return base

    async def proxy_http(
        self,
        request: web.Request,
        *,
        backend_id: str,
        backend_port: int,
        upstream_path: str,
        username: str,
        available_backends: list[str],
    ) -> web.StreamResponse:
        upstream_url = self.build_upstream_url(backend_port, upstream_path, request.rel_url.query_string)
        upstream_headers = self._build_upstream_headers(request, username, backend_id)

        # Some upstream services (including MATLAB web services) are strict about
        # JSON payload framing and can reject chunked transfer bodies. Forward a
        # concrete byte payload so aiohttp sets Content-Length for upstream.
        data = await request.read() if request.can_read_body else None

        try:
            async with self._client.request(
                method=request.method,
                url=upstream_url,
                headers=upstream_headers,
                data=data,
                allow_redirects=False,
                timeout=self._timeout,
            ) as upstream_resp:
                content_type = upstream_resp.headers.get("Content-Type", "")
                should_inject = content_type.lower().startswith("text/html") and request.method != "HEAD"

                headers = self._copy_response_headers(upstream_resp.raw_headers)

                if should_inject:
                    body_text = await upstream_resp.text(errors="ignore")
                    snippet = build_injection_snippet(
                        username=username,
                        current_backend=backend_id,
                        available_backends=available_backends,
                    )
                    body = inject_html(body_text, snippet).encode(upstream_resp.charset or "utf-8", errors="ignore")
                    headers.pop("Content-Length", None)
                    headers.pop("content-length", None)
                    headers.pop("Content-Encoding", None)
                    headers.pop("content-encoding", None)
                    return web.Response(status=upstream_resp.status, headers=headers, body=body)

                body = await upstream_resp.read()
                return web.Response(status=upstream_resp.status, headers=headers, body=body)

        except (ClientConnectionError, asyncio.TimeoutError) as exc:
            LOGGER.exception("Upstream HTTP proxy error for backend=%s url=%s", backend_id, upstream_url)
            return web.Response(
                status=502,
                content_type="text/html",
                text=(
                    "<html><body><h1>502 Bad Gateway</h1>"
                    f"<p>Backend <code>{backend_id}</code> on port <code>{backend_port}</code> is unavailable.</p>"
                    f"<p>Details: {type(exc).__name__}</p>"
                    "</body></html>"
                ),
            )

    async def proxy_websocket(
        self,
        request: web.Request,
        *,
        backend_id: str,
        backend_port: int,
        upstream_path: str,
        username: str,
    ) -> web.StreamResponse:
        upstream_url = self.build_upstream_url(backend_port, upstream_path, request.rel_url.query_string)
        if upstream_url.scheme == "http":
            upstream_url = upstream_url.with_scheme("ws")

        upstream_headers = self._build_upstream_headers(request, username, backend_id)

        downstream_ws = web.WebSocketResponse(autoping=True)
        await downstream_ws.prepare(request)

        try:
            upstream_ws = await self._client.ws_connect(
                upstream_url,
                headers=upstream_headers,
                timeout=self._timeout,
                autoclose=True,
                autoping=True,
                max_msg_size=0,
            )
        except (ClientConnectionError, asyncio.TimeoutError):
            LOGGER.exception("Upstream WebSocket connection failed backend=%s url=%s", backend_id, upstream_url)
            await downstream_ws.send_str("Upstream WebSocket unavailable")
            await downstream_ws.close(code=1011, message=b"bad gateway")
            return downstream_ws

        async def to_upstream() -> None:
            async for msg in downstream_ws:
                if msg.type == WSMsgType.TEXT:
                    await upstream_ws.send_str(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await upstream_ws.send_bytes(msg.data)
                elif msg.type == WSMsgType.PING:
                    await upstream_ws.ping()
                elif msg.type == WSMsgType.PONG:
                    await upstream_ws.pong()
                elif msg.type == WSMsgType.CLOSE:
                    await upstream_ws.close()

        async def to_downstream() -> None:
            async for msg in upstream_ws:
                await self._relay_ws_message(downstream_ws, msg)

        tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_downstream())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            with contextlib.suppress(asyncio.CancelledError):
                _ = task.result()

        await upstream_ws.close()
        await downstream_ws.close()
        return downstream_ws

    @staticmethod
    async def _relay_ws_message(target: web.WebSocketResponse, msg: WSMessage) -> None:
        if msg.type == WSMsgType.TEXT:
            await target.send_str(msg.data)
        elif msg.type == WSMsgType.BINARY:
            await target.send_bytes(msg.data)
        elif msg.type == WSMsgType.PING:
            await target.ping()
        elif msg.type == WSMsgType.PONG:
            await target.pong()
        elif msg.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR}:
            await target.close()
