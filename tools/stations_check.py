"""Whether a station plays: connect, read a fixed number of bytes, and find real audio frames in them.

"Plays" means what it means to the house. The check fetches a station the way the master's own
source does - the same request headers (``FETCH_HEADERS``), the same playlist and descriptor
resolution (``open_stream``, which decides each hop exactly as ``resolve_stream_url`` does), the
same httpx client without a deadline of its own - and asks the master's own frame parser
(``find_frame``) whether the bytes are MP3 or ADTS. A station that answers HTML, a playlist
pointing nowhere, or a Shoutcast ``ICY 200 OK`` status line that httpx cannot parse fails here
exactly as it would fail in the house. The answer that is already audio is the one read, so a
station that streams at once costs one request.

**Where a check may go.** Every request, redirects included, is refused when its address names a
literal private or local host (``names_a_non_public_host``, the library's own rule), and every
connection is opened only after its host is resolved and EVERY address it resolves to passes the
``AddressGuard``'s policy; the connection then goes to an address that was checked, never to a
second lookup. The guard is the house's own (``adapters/netguard.py``), the one its library fetch
connects through, so a station the check passed is one the house may connect to. A refusal
fails the check as ``private_address`` before anything is fetched. A host the resolver cannot
even ask for (an empty DNS label, one over 63 characters: ``getaddrinfo`` raises
``UnicodeError`` before any lookup), or one httpx cannot decode (an ``xn--`` label that is no valid
IDNA A-label), fails it as ``invalid_host``, whichever hop named it. A port
outside 1 to 65535 (httpx reads any number as one) fails it as ``refused`` before its host is
looked up, whichever hop named it. The resolver and the policy are the guard's two fields, so a
test can reach stations on the loopback while the default policy (``is_public_host``, address by
address) refuses it.

**HLS** is not a stream the house plays, so a check fails as ``hls`` when any hop is an ``.m3u8``
address, answers an HLS content type, or reads as an HLS playlist (``#EXTM3U`` first, an
``#EXT-X-`` tag in it) - a playlist read on the way, or the stream's own first bytes.

One deadline covers the whole check, resolution included: a station that sends a few bytes and
then stalls is not playable, so the bytes must all arrive within ``timeout_s``.

``check_all`` runs checks with at most ``concurrency`` in flight and pulls the next candidate only
when a slot frees, so a night of tens of thousands of candidates holds ``concurrency`` of them at a
time, never the list. ``stream_client`` pools exactly that many connections, so no check waits for
a connection inside its deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from stations_model import NightReason

from soundtouch_zonemaster.adapters.netguard import (
    DEFAULT_GUARD,
    AddressGuard,
    GuardRefusal,
    GuardRefusedError,
    guarded_client,
    is_public_address,
    resolve_host,
)
from soundtouch_zonemaster.adapters.soundtouch.probe import HLS_TYPES, audio_codec, holds_hls
from soundtouch_zonemaster.adapters.soundtouch.source import FETCH_HEADERS, media_type, open_stream, readable_url

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable

    from soundtouch_zonemaster.adapters.soundtouch.source import Hop
    from soundtouch_zonemaster.domain.enums import Codec

__all__ = [
    "DEFAULT_GUARD",
    "HLS_TYPES",
    "AddressGuard",
    "CheckResult",
    "HostGate",
    "audio_codec",
    "check_all",
    "check_stream",
    "is_public_address",
    "resolve_host",
    "stream_client",
]


@dataclass(slots=True)
class _HostSlot:
    semaphore: asyncio.Semaphore
    users: int = 0
    """Checks holding or waiting for this host; the slot goes when the last one leaves."""


def _host_key(url: str) -> str:
    """The host a station's URL names, as one spelling: lower case (httpx's), no trailing dot, no port.

    A URL httpx cannot read is its own key.
    """
    parsed = readable_url(url)
    if parsed is None:
        return url
    return parsed.host.removesuffix(".") or url


class HostGate:
    """At most ``per_host`` checks against one host at a time.

    The gate is held around a whole check, outside its deadline, so waiting for a busy host does
    not eat into the time a check has. It counts the host of the station's own URL; a redirect to
    another host is not counted again. It holds an entry only for a host that has a check running
    or waiting, so its size is bounded by the night's ``concurrency``, never by the candidates.
    """

    def __init__(self, *, per_host: int) -> None:
        if per_host < 1:
            message = f"per_host must be at least 1, got {per_host}"
            raise ValueError(message)
        self._per_host = per_host
        self._slots: dict[str, _HostSlot] = {}

    @property
    def hosts(self) -> int:
        """How many hosts have a check running or waiting."""
        return len(self._slots)

    @contextlib.asynccontextmanager
    async def hold(self, url: str) -> AsyncGenerator[None]:
        """A turn at ``url``'s host, for the length of the block."""
        host = _host_key(url)
        slot = self._slots.get(host)
        if slot is None:
            slot = self._slots[host] = _HostSlot(asyncio.Semaphore(self._per_host))
        slot.users += 1
        try:
            async with slot.semaphore:
                yield
        finally:
            slot.users -= 1
            if slot.users == 0:
                del self._slots[host]


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One station's verdict; ``codec`` is what the bytes held, set only when ``ok``."""

    ok: bool
    codec: Codec | None
    reason: NightReason


_NIGHT_REASON_OF = {
    GuardRefusal.PRIVATE_ADDRESS: NightReason.PRIVATE_ADDRESS,
    GuardRefusal.INVALID_HOST: NightReason.INVALID_HOST,
    GuardRefusal.BAD_PORT: NightReason.REFUSED,
}
"""What a night records for each rule of the guard. A port no socket can connect to is ``refused``,
as a connection that was refused is."""


class _CheckRefusedError(Exception):
    """A rule of the check refused a hop before anything was fetched from it; ``reason`` says which."""

    def __init__(self, reason: NightReason, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def _reason_of(refused: _CheckRefusedError | GuardRefusedError) -> NightReason:
    """What a night records for a hop the check or the guard refused."""
    if isinstance(refused, GuardRefusedError):
        return _NIGHT_REASON_OF[refused.refusal]
    return refused.reason


async def _judge_request(request: httpx.Request) -> None:
    """Every request a check sends, redirects included, after the guard's own rule and before it is sent."""
    if request.url.path.lower().endswith(".m3u8"):
        message = f"{request.url} is an HLS playlist"
        raise _CheckRefusedError(NightReason.HLS, message)


async def _judge_response(response: httpx.Response) -> None:
    """Every answer a check receives, redirects included, before its body is read."""
    if media_type(response) in HLS_TYPES:
        message = f"{response.url} answers {media_type(response)}"
        raise _CheckRefusedError(NightReason.HLS, message)


def _refuse_hls(hop: Hop) -> None:
    """A playlist read on the way that is HLS ends the check before its segment is asked for."""
    if holds_hls(hop.text):
        message = f"{hop.url} is an HLS playlist"
        raise _CheckRefusedError(NightReason.HLS, message)


def stream_client(*, concurrency: int, guard: AddressGuard = DEFAULT_GUARD) -> httpx.AsyncClient:
    """The client every check of a night shares: the master's headers, redirects followed, no deadline.

    It pools ``concurrency`` connections, one for every check that may run at once, and every
    request and connection it makes passes the rules above.
    """
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    return guarded_client(
        headers=dict(FETCH_HEADERS),
        guard=guard,
        limits=limits,
        event_hooks={"request": [_judge_request], "response": [_judge_response]},
    )


_HTTP_OK = 200
"""Only a plain 200 is a station. Not ``httpx.codes.OK``: its members are declared as ``(200, "OK")``
tuples, so pyright reads every comparison with an ``int`` status as always unequal."""


def _quiet(_kind: str, _text: str) -> None:
    """``open_stream`` narrates each hop; a night's checks are judged by their verdicts instead."""


def _failed(reason: NightReason) -> CheckResult:
    return CheckResult(ok=False, codec=None, reason=reason)


async def _read_head(response: httpx.Response, read_bytes: int) -> CheckResult:
    if response.status_code != _HTTP_OK:
        return _failed(NightReason.HTTP_STATUS)
    head = bytearray()
    async for chunk in response.aiter_bytes():
        head += chunk
        if len(head) >= read_bytes:
            break
    data = bytes(head[:read_bytes])
    if holds_hls(data.decode("utf-8", "replace")):
        return _failed(NightReason.HLS)
    codec = audio_codec(data)
    if len(data) < read_bytes:
        return _failed(NightReason.ENDED if codec is not None else NightReason.NOT_AUDIO)
    if codec is None:
        return _failed(NightReason.NOT_AUDIO)
    return CheckResult(ok=True, codec=codec, reason=NightReason.OK)


async def check_stream(client: httpx.AsyncClient, url: str, *, read_bytes: int, timeout_s: float) -> CheckResult:
    """Fetch ``url`` as the master would and judge the first ``read_bytes`` of it, all within ``timeout_s``."""
    try:
        async with asyncio.timeout(timeout_s), open_stream(client, url, _quiet, examine=_refuse_hls) as opened:
            return await _read_head(opened.response, read_bytes)
    except (_CheckRefusedError, GuardRefusedError) as refused:
        return _failed(_reason_of(refused))
    except TimeoutError:
        return _failed(NightReason.TIMEOUT)
    except httpx.ProtocolError:
        return _failed(NightReason.PROTOCOL)
    except (httpx.HTTPError, httpx.InvalidURL):
        return _failed(NightReason.REFUSED)
    except UnicodeError:
        # httpx reads the host of every URL it asks for, a redirect's Location included, and idna
        # raises UnicodeError (not httpx.InvalidURL) for an xn-- label that is no valid A-label.
        # The station named a host nobody can ask for, which is that station's failure, never an
        # exception out of the night. Not ValueError at large: any other one is a defect.
        return _failed(NightReason.INVALID_HOST)


async def check_all[T](
    items: AsyncIterable[T], check: Callable[[T], Awaitable[CheckResult]], *, concurrency: int
) -> AsyncGenerator[tuple[T, CheckResult]]:
    """Each item with its verdict, in the order the checks finish, at most ``concurrency`` running.

    The next item is taken from ``items`` only when a check finishes. A consumer that stops early
    (``aclose``, or an exception) cancels the checks still running.
    """
    if concurrency < 1:
        message = f"concurrency must be at least 1, got {concurrency}"
        raise ValueError(message)
    source = aiter(items)
    running: dict[asyncio.Task[CheckResult], T] = {}
    exhausted = False
    try:
        while True:
            while not exhausted and len(running) < concurrency:
                try:
                    item = await anext(source)
                except StopAsyncIteration:
                    exhausted = True
                    break
                running[asyncio.ensure_future(check(item))] = item
            if not running:
                return
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                yield running.pop(task), task.result()
    finally:
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
