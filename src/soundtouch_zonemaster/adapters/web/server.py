"""uvicorn, serving the page on the zone service's own event loop.

Two things uvicorn does by default would harm the house and are turned off. It installs SIGINT and
SIGTERM handlers while it serves (``Server.capture_signals``) and re-raises the signal when it
returns: here the service's own handler (``lib_cli_exit_tools``) must see SIGINT, because the
house is stood down in a ``finally`` that only the service's stop runs. And it believes
``X-Forwarded-For`` from trusted proxies (``proxy_headers``): the page judges the TCP peer alone.

uvicorn logs through the stdlib loggers ``uvicorn.error`` and ``uvicorn.access``, which nothing in
this service configures, so its lines would reach Python's last-resort handler on stderr without
a stamp. While the page serves, the access logger is silent and ``uvicorn.error`` speaks only from
WARNING up, into the service's narration, once a minute at most: a host that sends junk decides
how often uvicorn warns.

Every request head has a deadline, ``HEAD_TIMEOUT_S``, which uvicorn does not give it: a
connection that opens and says nothing would otherwise hold one of the page's sixteen slots for
good, and sixteen of them, from any address on the LAN, would answer every later request 503
until the service restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
import time
from typing import TYPE_CHECKING, Final

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from ...application.errors import PageServerError
from ...application.ports import PAGE_STOP_BOUND_S
from .app import FAILURE_LINE_EVERY_S, build_app
from .lines import OncePer
from .static import STATIC_ROOT, StaticBundle

if TYPE_CHECKING:
    from collections.abc import Generator

    from uvicorn.protocols.http.h11_impl import RequestResponseCycle

    from ...application.ports import HouseFace, PageServer
    from ...domain.logfn import LogFn
    from ...domain.webaccess import AllowedSubnets, PageAddress

__all__ = ["HEAD_TIMEOUT_S", "UVICORN_LOGGERS", "open_page_server"]

_KEEP_ALIVE_S: Final = 5
HEAD_TIMEOUT_S: Final = float(_KEEP_ALIVE_S)
"""How long a connection may take to send a complete request head: after it opens, and after each answer.

The same five seconds a kept-alive connection gets to start its next request, so an open
connection is never held longer for saying nothing before its first request than after it."""

UVICORN_LOGGERS: Final = ("uvicorn.error", "uvicorn.access")
_GRACEFUL_S: Final = 2.0
_MAX_CONNECTIONS: Final = 16
_BACKLOG: Final = 32
_MAX_HEAD_BYTES: Final = 16 * 1024


class _HeadTimed(H11Protocol):
    """uvicorn's h11 protocol, with a deadline on every request head.

    Written against uvicorn 0.56 (``h11_impl``), which arms its keep-alive timer only once a
    response is complete and cancels it at every byte that arrives: a connection that opens and
    sends nothing, or sends its head a byte at a time, is never closed. The guard cannot see such a
    connection, because it is handed a request only once its head is complete, so the deadline has
    to live here. It runs from the moment the connection opens, and again from each answer when no
    further request has begun; data arriving does not reset it, only a complete head ends it.
    """

    _head_deadline: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # the type H11Protocol takes
        super().connection_made(transport)
        self._head_due()

    def on_response_complete(self) -> None:
        answered = self.cycle
        super().on_response_complete()
        if self.cycle is answered:  # no pipelined request began inside the call above
            self._head_due()

    def connection_lost(self, exc: Exception | None) -> None:
        if self._head_deadline is not None:
            self._head_deadline.cancel()
        super().connection_lost(exc)

    def _head_due(self) -> None:
        """Close the connection ``HEAD_TIMEOUT_S`` from now unless a new request head arrives first."""
        if self._head_deadline is not None:
            self._head_deadline.cancel()
        waiting_after = self.cycle
        self._head_deadline = self.loop.call_later(HEAD_TIMEOUT_S, self._no_head, waiting_after)

    def _no_head(self, waiting_after: RequestResponseCycle | None) -> None:
        if self.cycle is waiting_after and not self.transport.is_closing():
            self.transport.close()


class _QuietServer(uvicorn.Server):
    """uvicorn without its signal handlers: the service owns SIGINT."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


class _Narrated(logging.Handler):
    """uvicorn's own warnings, as page lines in the service's narration, once a minute at most."""

    def __init__(self, log: LogFn) -> None:
        super().__init__(level=logging.WARNING)
        self._log = log
        self._limit = OncePer(window_s=FAILURE_LINE_EVERY_S, clock=time.monotonic)

    def emit(self, record: logging.LogRecord) -> None:
        held = self._limit.admit("uvicorn")
        if held is not None:
            more = f" ({held} more not logged)" if held else ""
            self._log("page", f"page: uvicorn: {record.getMessage()}{more}")


@contextlib.contextmanager
def _uvicorn_into(log: LogFn) -> Generator[None]:
    """While the page serves: uvicorn's access lines off, its warnings into ``log``; put back after."""
    error, access = (logging.getLogger(name) for name in UVICORN_LOGGERS)
    saved = [(logger, logger.level, logger.propagate, list(logger.handlers)) for logger in (error, access)]
    handler = _Narrated(log)
    error.setLevel(logging.WARNING)
    error.handlers, error.propagate = [handler], False
    access.setLevel(logging.CRITICAL + 1)
    access.handlers, access.propagate = [], False
    try:
        yield
    finally:
        for logger, level, propagate, handlers in saved:
            logger.setLevel(level)
            logger.handlers, logger.propagate = handlers, propagate


class UvicornPageServer:
    """The page at ``address`` until cancelled, said once it listens; a bind failure is a PageServerError."""

    def __init__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> None:
        self._host, self._port, self._log = address.host, address.port, log
        self._address, self._access, self._house = address, access, house

    def _config(self, bundle: StaticBundle) -> uvicorn.Config:
        app = build_app(house=self._house, access=self._access, address=self._address, bundle=bundle, log=self._log)
        return uvicorn.Config(
            app,
            host=self._host,
            port=self._port,
            log_config=None,
            access_log=False,
            proxy_headers=False,
            server_header=False,
            date_header=False,
            http=_HeadTimed,
            ws="none",
            lifespan="off",
            limit_concurrency=_MAX_CONNECTIONS,
            timeout_keep_alive=_KEEP_ALIVE_S,
            timeout_graceful_shutdown=int(_GRACEFUL_S),
            backlog=_BACKLOG,
            h11_max_incomplete_event_size=_MAX_HEAD_BYTES,
        )

    async def serve(self) -> None:
        # Read off the loop: the bundle is small, but a disk that stalls must stall the page, not
        # the zone's clock and frames.
        bundle = await asyncio.to_thread(StaticBundle.load, STATIC_ROOT)
        sock = self._bind()
        # Said only now: a page announced before its bind would point at a port that is not there.
        self._log("page", f"page: {self._address.url} for {', '.join(self._access.texts())}")
        try:
            server = _QuietServer(self._config(bundle))
            serving = asyncio.ensure_future(server.serve(sockets=[sock]))
            with _uvicorn_into(self._log):
                await self._until_stopped(server, serving)
        finally:
            sock.close()

    @staticmethod
    async def _until_stopped(server: uvicorn.Server, serving: asyncio.Future[None]) -> None:
        """Serve until cancelled, then stop within ``PAGE_STOP_BOUND_S``: gracefully, then by force."""
        try:
            await asyncio.shield(serving)
        except asyncio.CancelledError:
            server.should_exit = True
            with contextlib.suppress(TimeoutError, Exception):
                async with asyncio.timeout(PAGE_STOP_BOUND_S):
                    await asyncio.shield(serving)
            if not serving.done():
                server.force_exit = True
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)
            raise

    def _bind(self) -> socket.socket:
        family = socket.AF_INET6 if ":" in self._host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self._host, self._port))
            sock.listen(_BACKLOG)
        except OSError as exc:
            sock.close()
            reason = "taken" if exc.errno == errno.EADDRINUSE else (exc.strerror or type(exc).__name__)
            message = f"cannot listen on {self._host}:{self._port}: {reason}"
            raise PageServerError(message) from None
        sock.settimeout(0.0)
        return sock


def open_page_server(*, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer:
    """The production ``OpenPageServer``."""
    return UvicornPageServer(address=address, access=access, house=house, log=log)
