"""Where a fetch of a station from the public library may connect: public addresses, checked at connect.

A library station's address comes from a public catalogue, so it is untrusted input: the import
refuses an address that names a private or local host in its text (``domain/addresses.py``), but a
public-looking name can resolve to a private address, a redirect can name one, and a playlist can
list one. So every request a library fetch sends, redirects included, is refused when its address
names a literal non-public host, and every connection is opened only after its host is resolved and
EVERY address it resolves to passes the guard's policy; the connection then goes to an address that
was checked, never to a second lookup.

The guard is the curator's stream check's, moved here so the house's own fetch and its probe use
the very same rules (``tools/stations_check.py`` imports it back). It is a top-level adapter, in no
family, like ``http_client``: the SoundTouch adapter's stream source and the curator both use it.

A refusal raises :class:`GuardRefusedError`, whose :class:`GuardRefusal` says which rule refused,
before anything is sent to the host. A house channel is never fetched through this: it may name the
house's own music daemon on the LAN, which is the point of a house channel.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import threading
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, cast

import httpcore
import httpx

from ..domain.addresses import is_a_usable_port, is_public_host, names_a_non_public_host
from .http_client import client_without_deadline, transport_through

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence

__all__ = [
    "DEFAULT_GUARD",
    "DEFAULT_LIMITS",
    "Address",
    "AddressGuard",
    "GuardRefusal",
    "GuardRefusedError",
    "guarded_backend",
    "guarded_client",
    "is_public_address",
    "refuse_a_non_public_request",
    "resolve_host",
]

type Address = ipaddress.IPv4Address | ipaddress.IPv6Address
type Resolver = Callable[[str, int], Awaitable[Sequence[Address]]]
type AddressPolicy = Callable[[Address], bool]

DEFAULT_LIMITS: Final = httpx.Limits()
"""httpx's own connection limits, for a guarded client that fetches one station at a time."""


class GuardRefusal(StrEnum):
    """Which rule of the guard refused a request, before anything was sent to the host."""

    PRIVATE_ADDRESS = "private_address"
    """The address names, or its host resolves to, a host the house must not be sent to."""
    INVALID_HOST = "invalid_host"
    """The host is one no resolver can ask for: an empty DNS label, or one over 63 characters."""
    BAD_PORT = "bad_port"
    """The port is outside 1 to 65535: httpx reads any number as one, and no socket can connect to it."""


class GuardRefusedError(Exception):
    """A rule of the guard refused a request before it was sent; ``refusal`` says which.

    Not an ``httpx`` error on purpose: a caller that retries a station whose connection failed must
    not retry one the guard refused, because the same rule refuses it again.
    """

    def __init__(self, refusal: GuardRefusal, detail: str) -> None:
        super().__init__(detail)
        self.refusal = refusal


type _SockAddr = tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes]
type _AddrInfo = list[tuple[socket.AddressFamily, socket.SocketKind, int, str, _SockAddr]]
"""What ``socket.getaddrinfo`` answers, as typeshed declares it."""


def _settle(answer: asyncio.Future[_AddrInfo], infos: _AddrInfo | None, failure: BaseException | None) -> None:
    if answer.done():
        return  # the lookup was given up on: a stop cancelled it
    if failure is not None:
        answer.set_exception(failure)
    else:
        answer.set_result(infos if infos is not None else [])


async def resolve_host(host: str, port: int) -> tuple[Address, ...]:
    """Every address ``host`` resolves to, in the resolver's order, each once.

    The system resolver blocks a thread and cannot be taken back, so it runs on a daemon thread of
    its own rather than in the loop's default executor: ``asyncio.run`` joins that executor when
    the service ends, and a stop that cancelled a lookup against a resolver that stopped answering
    would wait out glibc's timeouts, several seconds per server. A thread left behind answers into
    a future nobody waits for, or a loop that is closed, and is gone with the process.
    """
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[_AddrInfo] = loop.create_future()

    def lookup() -> None:
        infos: _AddrInfo | None = None
        failure: BaseException | None = None
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except Exception as exc:  # noqa: BLE001 - handed to the awaiting coroutine whole, never swallowed
            failure = exc
        with contextlib.suppress(RuntimeError):  # the loop closed while the resolver was still asked
            loop.call_soon_threadsafe(_settle, answer, infos, failure)

    threading.Thread(target=lookup, name=f"resolve {host}", daemon=True).start()
    infos = await answer
    found = (info[4][0] for info in infos)
    return tuple(dict.fromkeys(ipaddress.ip_address(addr) for addr in found if isinstance(addr, str)))


def is_public_address(address: Address) -> bool:
    """The library's own rule for a host, applied to one resolved address."""
    return is_public_host(str(address))


@dataclass(frozen=True, slots=True)
class AddressGuard:
    """How a guarded fetch resolves a station's host, and which of the addresses it may connect to.

    The two are fields so a test can reach stations on the loopback (a resolver that knows a test
    name, a policy that allows the loopback) while the production guard refuses it.
    """

    resolve: Resolver = resolve_host
    allows: AddressPolicy = is_public_address


DEFAULT_GUARD: Final = AddressGuard()
"""The production guard: the system resolver, and public addresses only."""


def _anyio_backend() -> httpcore.AsyncNetworkBackend:
    """httpcore's own anyio backend, typed as the interface it implements.

    httpcore defines a stand-in class of the same name for when anyio is missing, and the type
    checker reads that stand-in, which has none of the interface. anyio is always there: httpx
    depends on it.
    """
    return cast("httpcore.AsyncNetworkBackend", httpcore.AnyIOBackend())


class _GuardedBackend(httpcore.AsyncNetworkBackend):
    """httpcore's own backend, connecting only once every address of the host is allowed, and only to one of those."""

    def __init__(self, guard: AddressGuard) -> None:
        self._guard = guard
        self._inner = _anyio_backend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if not is_a_usable_port(port):
            # asyncio's connect would raise OverflowError, out of anyio's task group as an
            # ExceptionGroup: neither is an httpx error, so no caller would expect it.
            message = f"{host}: port {port} is outside 1 to 65535"
            raise GuardRefusedError(GuardRefusal.BAD_PORT, message)
        addresses = await self._addresses(host, port)
        refused = [str(address) for address in addresses if not self._guard.allows(address)]
        if refused:
            message = f"{host} resolves to {', '.join(refused)}, which a library fetch may not connect to"
            raise GuardRefusedError(GuardRefusal.PRIVATE_ADDRESS, message)
        failure = httpcore.ConnectError(f"{host}: no address to connect to")
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    str(address), port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except httpcore.ConnectError as exc:
                failure = exc
        raise failure

    async def _addresses(self, host: str, port: int) -> tuple[Address, ...]:
        try:
            return (ipaddress.ip_address(host),)
        except ValueError:
            pass
        try:
            found = tuple(await self._guard.resolve(host, port))
        except OSError as exc:
            message = f"{host} does not resolve: {exc}"
            raise httpcore.ConnectError(message) from exc
        except UnicodeError as exc:
            # getaddrinfo encodes the name before it asks anybody and raises UnicodeError (not an
            # OSError) for an empty label or one over 63 characters. Such a host can come from a
            # redirect or a playlist entry the import never saw. Any other ValueError from the
            # resolver is a defect, not a name nobody can ask for, so it is not caught here.
            message = f"{host} cannot be asked for: {exc}"
            raise GuardRefusedError(GuardRefusal.INVALID_HOST, message) from exc
        if not found:
            message = f"{host} resolves to no address"
            raise httpcore.ConnectError(message)
        return found

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        del timeout, socket_options
        message = f"a station is never a unix socket ({path})"
        raise httpcore.ConnectError(message)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def guarded_backend(guard: AddressGuard) -> httpcore.AsyncNetworkBackend:
    """The network backend that opens a connection only to an address ``guard`` allows."""
    return _GuardedBackend(guard)


async def refuse_a_non_public_request(request: httpx.Request) -> None:
    """Every request a guarded client sends, redirects included, before it is sent.

    A literal address is never resolved, so the backend's policy would pass whatever the request
    names; this is the rule for the text: a literal non-public address, a numeric spelling of one,
    or localhost.
    """
    if names_a_non_public_host(str(request.url)):
        message = f"{request.url.host} is a private or local host"
        raise GuardRefusedError(GuardRefusal.PRIVATE_ADDRESS, message)


def guarded_client(
    *,
    headers: dict[str, str],
    guard: AddressGuard = DEFAULT_GUARD,
    limits: httpx.Limits = DEFAULT_LIMITS,
    event_hooks: Mapping[str, list[Callable[..., Any]]] | None = None,
) -> httpx.AsyncClient:
    """A client that follows redirects and sends nothing to a host ``guard`` refuses; no deadline of its own.

    :func:`refuse_a_non_public_request` runs before any request hook the caller adds, so a caller's
    own judgement of a request never sees one the guard refuses.
    """
    hooks: dict[str, list[Callable[..., Any]]] = {"request": [refuse_a_non_public_request], "response": []}
    for name, added in (event_hooks or {}).items():
        hooks.setdefault(name, []).extend(added)
    return client_without_deadline(
        headers=headers,
        follow_redirects=True,
        transport=transport_through(guarded_backend(guard), limits=limits),
        event_hooks=hooks,
    )
