"""Who may ask, by what name, how much they may send, and the headers every answer carries.

Pure ASGI middleware rather than Starlette's BaseHTTPMiddleware: it runs before routing and sees
the TCP peer uvicorn puts in ``scope["client"]``. A peer outside the subnets gets 403, and a
request whose ``Host`` is not the page's own address or one of ``web.host_names`` gets 421 even
from an allowed peer: that is what keeps a site on the internet, opened in a browser in the house,
from reaching the page through a name it pointed at this address (DNS rebinding). Both refusals
close the connection, so a refused host costs one request, not a kept-alive stream of them, and
each refused address is named in the log once. A request that changes something is refused 403 when
another site's page sent it: the browser of somebody in the house is an allowed peer naming the right
host, so neither check above sees that, and only what the browser says of the sending page does. It
reads a request's body whole before any
route runs, holding at most ``MAX_BODY_BYTES + 1`` bytes, answers 413 itself past the cap, and
hands the route the buffered body. Counting the body only as a route reads it let a route that
never reads its body (the favourite PUT) answer 204 to an oversized request, and an error raised
from inside the app is answered by Starlette's own error handling before this guard sees it.

The whole body must arrive within ``REQUEST_TIMEOUT_S`` of the head, or the request is answered
408 and its connection closed: a head that declares a body and never sends it would otherwise
hold its connection, and one of the page's slots, for good. A peer that goes away before its body
is whole is answered nothing, and its request reaches no route.
"""

import asyncio
import enum
import json
from typing import TYPE_CHECKING, Final

from ...domain.webaccess import plain_peer
from .lines import RefusedPeers

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from ...domain.logfn import LogFn
    from ...domain.webaccess import AllowedSubnets, PageAddress

__all__ = ["MAX_BODY_BYTES", "REQUEST_TIMEOUT_S", "SECURITY_HEADERS", "PageGuard"]

MAX_BODY_BYTES: Final = 4096
"""Larger than any request the page sends: its longest body is one key and one number."""

_READING: Final = frozenset({"GET", "HEAD"})
"""The methods that change nothing, which any page may ask: a browser shows it none of the answer."""

REQUEST_TIMEOUT_S: Final = 5
"""How long a connection may take for each part of a request: its head, then its whole body.

The server times the head (``server.HEAD_TIMEOUT_S``, also its keep-alive), this guard the body:
one value, so no part of a request holds a connection longer than an idle kept-alive one."""

SECURITY_HEADERS: Final[tuple[tuple[bytes, bytes], ...]] = (
    (
        b"content-security-policy",
        b"default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
        b"frame-ancestors 'none'; object-src 'none'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)


class _NoBody(enum.Enum):
    """Why a request has no body to hand on."""

    TOO_LARGE = enum.auto()
    LATE = enum.auto()
    GONE = enum.auto()


class PageGuard:
    """Refuse a peer outside the subnets (403), a ``Host`` that is not the page's (421), a change
    another site's page asks for (403), a body past the cap (413) or one that does not arrive in
    time (408); add the security headers."""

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
        peer = plain_peer(None if client is None else str(client[0]))
        if not self._access.allows(peer):
            line = self._refused.line_for(peer)
            if line is not None:
                self._log("page", line)
            await _refuse(send, 403, "forbidden", close=True)
            return
        if not self._address.allows_host(_the_one(b"host", scope)):
            await _refuse(send, 421, "misdirected", close=True)
            return
        if scope["method"] not in _READING and not self._from_the_page_itself(scope):
            await _refuse(send, 403, "forbidden", close=True)
            return
        body = await _whole_body(scope, receive)
        if body is _NoBody.TOO_LARGE:
            await _refuse(send, 413, "too_large")
        elif body is _NoBody.LATE:
            await _refuse(send, 408, "timeout", close=True)
        elif body is not _NoBody.GONE:  # gone: nobody is left to answer
            await self._app(scope, _replaying(body, receive), _with_headers(send))

    def _from_the_page_itself(self, scope: Scope) -> bool:
        """Whether a request that changes something can only have come from the page, or from no browser.

        A browser names the sending site in ``Origin``, ``null`` when it will not say; a program in
        the house names none, and may ask. ``POST`` must carry JSON as well, because it is the one
        such method a plain form may send to another site without asking first, and a form cannot
        send that type. The favourites' ``PUT`` and ``DELETE`` are always asked about first.
        """
        if any(name == b"origin" for name, _ in scope["headers"]):
            scheme, _, host = (_the_one(b"origin", scope) or "").partition("://")
            if scheme not in {"http", "https"} or not self._address.allows_host(host):
                return False
        if scope["method"] != "POST":
            return True
        kind = (_the_one(b"content-type", scope) or "").partition(";")[0]
        return kind.strip().lower() == "application/json"


def _the_one(header: bytes, scope: Scope) -> str | None:
    """The value of a header the request carries exactly once; None when it has none or several."""
    values = [value for name, value in scope["headers"] if name == header]
    return values[0].decode("latin-1") if len(values) == 1 else None


async def _whole_body(scope: Scope, receive: Receive) -> bytes | _NoBody:
    """The request's body, read whole before any route runs, or why there is none to hand on.

    A declared length past the cap is refused before a byte is read. A body sent in chunks with no
    length is kept only up to the cap plus one byte, which is enough to know it is too large. The
    whole body has ``REQUEST_TIMEOUT_S``, not each piece of it: a body trickled a byte at a time
    is as late as one never sent. A disconnect before the last piece leaves a body nobody can say
    is whole, so it is not handed on.
    """
    declared = dict(scope["headers"]).get(b"content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
        return _NoBody.TOO_LARGE
    body = bytearray()
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT_S):
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    return _NoBody.GONE
                body += message.get("body", b"")[: MAX_BODY_BYTES + 1 - len(body)]
                if len(body) > MAX_BODY_BYTES:
                    return _NoBody.TOO_LARGE
                if not message.get("more_body", False):
                    return bytes(body)
    except TimeoutError:
        return _NoBody.LATE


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
