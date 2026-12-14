"""Who may ask, by what name, how much they may send, and the headers every answer carries.

Pure ASGI middleware rather than Starlette's BaseHTTPMiddleware: it runs before routing and sees
the TCP peer uvicorn puts in ``scope["client"]``. A peer outside the subnets gets 403, and a
request whose ``Host`` is not the page's own address or one of ``web.host_names`` gets 421 even
from an allowed peer: that is what keeps a site on the internet, opened in a browser in the house,
from reaching the page through a name it pointed at this address (DNS rebinding). Both refusals
close the connection, so a refused host costs one request, not a kept-alive stream of them, and
each refused address is named in the log once. It reads a request's body whole before any
route runs, holding at most ``MAX_BODY_BYTES + 1`` bytes, answers 413 itself past the cap, and
hands the route the buffered body. Counting the body only as a route reads it let a route that
never reads its body (the favourite PUT) answer 204 to an oversized request, and an error raised
from inside the app is answered by Starlette's own error handling before this guard sees it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from .lines import RefusedPeers

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from ...domain.logfn import LogFn
    from ...domain.webaccess import AllowedSubnets, PageAddress

__all__ = ["MAX_BODY_BYTES", "SECURITY_HEADERS", "PageGuard"]

MAX_BODY_BYTES: Final = 4096
"""Larger than any request the page sends; M3a's requests carry no body at all."""

SECURITY_HEADERS: Final[tuple[tuple[bytes, bytes], ...]] = (
    (
        b"content-security-policy",
        b"default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
        b"frame-ancestors 'none'; object-src 'none'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)


class PageGuard:
    """Refuse a peer outside the subnets (403), a ``Host`` that is not the page's (421) or a body
    past the cap (413); add the security headers."""

    def __init__(self, app: ASGIApp, *, access: AllowedSubnets, address: PageAddress, log: LogFn) -> None:
        self._app = app
        self._access = access
        self._address = address
        self._log = log
        self._refused = RefusedPeers()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        client = scope.get("client")
        peer = None if client is None else str(client[0])
        if not self._access.allows(peer):
            line = self._refused.line_for(peer)
            if line is not None:
                self._log("page", line)
            await _refuse(send, 403, "forbidden", close=True)
            return
        if not self._address.allows_host(_host(scope)):
            await _refuse(send, 421, "misdirected", close=True)
            return
        body = await _whole_body(scope, receive)
        if body is None:
            await _refuse(send, 413, "too_large")
            return
        await self._app(scope, _replaying(body, receive), _with_headers(send))


def _host(scope: Scope) -> str | None:
    """The request's one ``Host`` header; None when it has none or several (both refused)."""
    hosts = [value for name, value in scope["headers"] if name == b"host"]
    return hosts[0].decode("latin-1") if len(hosts) == 1 else None


async def _whole_body(scope: Scope, receive: Receive) -> bytes | None:
    """The request's body, read whole before any route runs; None once it passes ``MAX_BODY_BYTES``.

    A declared length past the cap is refused before a byte is read. A body sent in chunks with no
    length is kept only up to the cap plus one byte, which is enough to know it is too large.
    """
    declared = dict(scope["headers"]).get(b"content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
        return None
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return bytes(body)
        body += message.get("body", b"")[: MAX_BODY_BYTES + 1 - len(body)]
        if len(body) > MAX_BODY_BYTES:
            return None
        if not message.get("more_body", False):
            return bytes(body)


def _replaying(body: bytes, receive: Receive) -> Receive:
    """A ``receive`` that hands the app the buffered body once, then what the connection says next."""
    replayed = False

    async def replay() -> Message:
        nonlocal replayed
        if replayed:
            return await receive()
        replayed = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def _with_headers(send: Send) -> Send:
    """A ``send`` that adds the security headers to the start of every answer the app gives."""

    async def sending(message: Message) -> None:
        if message["type"] == "http.response.start":
            message["headers"] = [*message.get("headers", []), *SECURITY_HEADERS]
        await send(message)

    return sending


async def _refuse(send: Send, status: int, code: str, *, close: bool = False) -> None:
    body = json.dumps({"ok": False, "error": code}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *SECURITY_HEADERS]
    if close:
        headers.append((b"connection", b"close"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
