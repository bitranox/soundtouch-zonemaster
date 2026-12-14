"""The station source: fetch the stream once, keep a ring of recent bytes with absolute offsets.

The zone master forwards the compressed source stream unchanged; slaves decode themselves. So the
master's only job here is to pull the station (following the local service's redirect to the real
stream) and remember the last few hundred kilobytes, addressed by absolute byte offset since the
station started. A slave that joins late is started a little behind the live edge and pulls
forward from there.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...domain.addresses import is_a_usable_port
from ...domain.enums import ContentType
from ...domain.frames import FrameIndex, find_frame
from ...domain.timeline import FrameTimeline, ZoneTimeline
from ..http_client import client_without_deadline
from ..netguard import DEFAULT_GUARD, AddressGuard, GuardRefusedError, guarded_client
from .orion import OrionBase

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping

    from ...application.ports import LocationResolver
    from ...domain.logfn import LogFn
    from ...domain.station import Station
    from .clock import Clock

__all__ = [
    "CODINGS_HTTPX_DECODES",
    "FETCH_HEADERS",
    "READ_TIMEOUT_S",
    "START_DELAY_US",
    "EncodedAnswerError",
    "Hop",
    "OpenedStream",
    "PlaybackDescriptor",
    "RingBuffer",
    "RingOverrunError",
    "StreamEndedError",
    "StreamSource",
    "codings_httpx_decodes",
    "is_a_usable_port",
    "media_type",
    "open_stream",
    "readable_url",
    "refuse_an_encoded_body",
    "resolve_stream_url",
]

START_DELAY_US = 3_000_000

FETCH_HEADERS: tuple[tuple[str, str], ...] = (
    ("User-Agent", "Bose_Lisa/27.0.6"),
    ("Icy-MetaData", "0"),
    ("Accept-Encoding", "identity"),
)
"""What the master sends when it fetches a station. The station library's stream check and the
house's audio probe send the same, so a station either calls playable is one this fetch can play
(tools/stations_check.py, probe.py).

``Accept-Encoding: identity`` replaces httpx's own ``gzip, deflate``: httpx inflates a whole raw
read before any read cap here sees a byte, and about 64 KB of gzip inflates to 64 MiB. A server that
compresses anyway, in a coding httpx would decode, is refused (:func:`refuse_an_encoded_body`), never decoded."""


class EncodedAnswerError(httpx.DecodingError):
    """A station answered with a content-encoded body (gzip, deflate, ...), refused before a byte is decoded."""


class _DecoderTable(Protocol):
    """The one name read from httpx's private decoder module: which codings it decodes, by name."""

    SUPPORTED_DECODERS: Mapping[str, object]


def codings_httpx_decodes(*, module: str = "httpx._decoders") -> frozenset[str] | None:
    """The ``Content-Encoding`` values the installed httpx decodes, ``identity`` left out; None when it cannot say.

    Read from httpx's own table rather than written out here, because the table depends on what is
    installed: ``br`` and ``zstd`` join ``gzip`` and ``deflate`` only with their optional packages,
    and a copied list would pass a coding through the day one of them arrives. The module is httpx's
    private one, so it is looked up by name and read through :class:`_DecoderTable`; should httpx
    move it, the answer is None and :func:`refuse_an_encoded_body` refuses every coding but
    ``identity`` rather than guess.
    """
    try:
        table = cast("_DecoderTable", importlib.import_module(module))
        names = frozenset(str(name).lower() for name in table.SUPPORTED_DECODERS)
    except (ImportError, AttributeError, TypeError):
        return None
    return names - {"identity"}


CODINGS_HTTPX_DECODES = codings_httpx_decodes()
"""What :func:`refuse_an_encoded_body` refuses, read once at import: httpx builds its table at its own."""


def refuse_an_encoded_body(response: httpx.Response, *, decodes: frozenset[str] | None = CODINGS_HTTPX_DECODES) -> None:
    """Raise :class:`EncodedAnswerError` if httpx would decode ``response``'s body; call it before reading one.

    Refused is a ``Content-Encoding`` naming any coding in ``decodes`` (:data:`CODINGS_HTTPX_DECODES`,
    httpx's own table), because httpx decodes each raw read whole: a cap applied to what it hands
    back bounds nothing of what it inflated to get there. A coding httpx does not know (``none``,
    ``utf-8``, a typo) it passes through undecoded, which inflates nothing, so such an answer is
    read as the plain bytes it is: refusing it would silence a station that plays for a header
    alone. With ``decodes`` None (httpx's table could not be read) every coding but ``identity`` is
    refused. Every fetch asks for ``identity`` (:data:`FETCH_HEADERS`), so only a server that
    ignores the request meets this.
    """
    coding = response.headers.get("content-encoding", "")
    parts = {part.strip().lower() for part in coding.split(",")} - {"", "identity"}
    if parts and (decodes is None or parts & decodes):
        message = f"answered with Content-Encoding {coding!r}, which is not read"
        raise EncodedAnswerError(message, request=response.request)


READ_TIMEOUT_S = 30.0
"""How long a station may send nothing before the fetch gives up on it and reconnects."""

ANSWER_TIMEOUT_S = 45.0
"""How long a request may take to answer with its headers: a connect budget plus one read's."""

_EARLY_END_SECONDS = 5.0
"""A stream that ended sooner than this is a broken connection, not a finished station."""

_FETCH_REPORT_INTERVAL_SECONDS = 5.0
"""How often the fetch loop logs its byte total; often enough to see a stall, rare enough to read."""


class RingOverrunError(LookupError):
    """The ring dropped the byte a caller still wants, because it kept going and the caller did not.

    A subclass of ``LookupError`` so the old contract still holds, and its OWN type because that is
    the whole point: at roughly eight megabytes the ring holds a few minutes of a 128 kbit/s
    station, so a slave off the radio for longer comes back asking for a byte that is gone. That is
    ordinary. Catching a bare ``LookupError`` to handle it would also swallow every ``KeyError``
    and ``IndexError`` raised anywhere under the same try, which is a different bug wearing this
    one's clothes.
    """


class StreamEndedError(LookupError):
    """A wait that can never be satisfied, because the source that filled this ring has stopped.

    Its own type, and not a ``TimeoutError``, because the whole defect it exists for is that the two
    are indistinguishable to the waiter and mean opposite things. A timeout says "not yet, ask
    again", which is right for a station that is slow; this says "never", which is the only thing
    that can stop a loop whose contract is that it may not answer a slave with nothing.

    Measured 2026-09-07: without it, two data loops outlived the zone's dissolve by 28 minutes,
    writing a line every 20 s each, with no socket to either speaker open (OPEN-WORK rank 28).
    """


class RingBuffer:
    """Bytes with absolute offsets; the oldest are dropped past ``max_bytes``."""

    def __init__(self, max_bytes: int = 8_000_000) -> None:
        self.max_bytes = max_bytes
        self._data = bytearray()
        self.start_offset = 0
        self.changed = asyncio.Condition()
        self.ended = False
        """Whether the source that fills this ring has stopped, so no byte can ever be added.

        Set once and never cleared: a source is not restarted, a new station gets a new ring.
        """

    @property
    def end_offset(self) -> int:
        return self.start_offset + len(self._data)

    async def append(self, chunk: bytes) -> None:
        async with self.changed:
            self._data += chunk
            overflow = len(self._data) - self.max_bytes
            if overflow > 0:
                del self._data[:overflow]
                self.start_offset += overflow
            self.changed.notify_all()

    async def end(self) -> None:
        """Say that no byte will ever be added, and wake everybody waiting for one.

        Waking them is half the point. A waiter is asleep inside the condition when a zone
        dissolves, so a flag nobody is notified about would only be read on the next timeout - and
        the timeout is exactly what this exists to stop being the answer.
        """
        async with self.changed:
            self.ended = True
            self.changed.notify_all()

    def read(self, offset: int, count: int) -> bytes:
        if offset < self.start_offset:
            raise RingOverrunError(f"offset {offset} already dropped (ring starts at {self.start_offset})")
        rel = offset - self.start_offset
        return bytes(self._data[rel : rel + count])

    async def wait_for(self, offset: int, count: int, *, timeout: float) -> None:
        """Block until ``count`` bytes from ``offset`` are present.

        Raises ``TimeoutError`` if they have not arrived in time, and :class:`StreamEndedError` if
        they never can. An ended ring RETURNS rather than raising while it still holds bytes at
        ``offset``: ending is not discarding, and what is already there is still owed to the caller
        that asked for it - the caller reads what there is and the loop above it is satisfied.
        """
        deadline = time.monotonic() + timeout
        async with self.changed:
            while self.end_offset < offset + count:
                if self.ended:
                    if self.end_offset > offset:
                        return
                    raise StreamEndedError(f"stream ended at {self.end_offset}, nothing at {offset}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"only {self.end_offset - offset} of {count} bytes at {offset}")
                # A wait that times out is not the caller's timeout: the deadline above owns
                # that. Re-check the condition instead.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.changed.wait(), remaining)


@dataclass
class StreamSource:
    """Fetches one station into a RingBuffer; ``t0_us`` is the master-clock time of byte 0."""

    station: Station
    ring: RingBuffer
    log: LogFn
    t0_us: int | None = None
    timeline: ZoneTimeline = field(default_factory=lambda: ZoneTimeline(t0_us=0))
    content_type: str = ""
    bytes_total: int = 0
    read_timeout_s: float = READ_TIMEOUT_S
    orion: LocationResolver | None = field(default=None, repr=False)
    """What completes a relative Orion location before it is fetched (``orion.py``).

    The master hands every source the one it holds, so the service registry is read once per run
    rather than once per station. ``None`` builds one against the default service base, which is
    what a source made on its own (a test, a measurement) needs.
    """
    guard: AddressGuard = field(default=DEFAULT_GUARD, repr=False)
    """Where a ``public_only`` station may be fetched from. A field so a test can reach a station on
    the loopback; the master hands every source its own."""
    _task: asyncio.Task[None] | None = field(default=None, repr=False)
    frames: FrameIndex = field(init=False, repr=False)
    frame_timeline: FrameTimeline | None = field(default=None, repr=False)
    _locations: LocationResolver = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.frames = FrameIndex(self.ring)
        self._locations = self.orion if self.orion is not None else OrionBase(log=self.log)

    def begin_at(self, t0_us: int) -> None:
        """Set byte 0's master-clock time, on the source AND on its byte timeline.

        The two must never disagree. A slave's PLAY carries ``t0_us`` while every placement is
        measured from ``timeline.t0_us``, so writing one alone tells the zone that its own stream
        began at clock zero: ``on_slave_state`` then reads each report as if PLAY had happened in
        1970, the ``sync`` line reports nonsense, and every later joiner is placed against it.
        Two callers set a start time, and having one method is what stops the second forgetting.

        The restart in ``placement.py`` is the exception and stays as it is: it replaces the whole
        timeline because it also moves byte 0, which is a different thing from naming its time.
        """
        self.t0_us = t0_us
        self.timeline.t0_us = t0_us

    def frame_position(self) -> FrameTimeline | None:
        """The zone's position in frames, created once the ring has shown what a frame is.

        Anchored on the stream's start: the first slave renders the first frame at or after
        byte ``timeline.t0_byte`` at ``t0_us``. Reset with the byte timeline on a restart.
        """
        if self.frame_timeline is None and self.t0_us is not None and self.frames.duration_us:
            first = self.frames.index_at_or_after(self.timeline.t0_byte)
            if first is not None:
                self.frame_timeline = FrameTimeline(duration_us=self.frames.duration_us, t0_us=self.t0_us, frame0=first)
        return self.frame_timeline

    def start(self, clock_now_us: Clock) -> None:
        self._task = asyncio.create_task(self._run(clock_now_us), name=f"source-{self.station.url_id}")

    async def stop(self) -> None:
        """End the fetch task and wait for it, without swallowing the caller's OWN cancellation.

        Waited for with :func:`asyncio.wait` rather than ``await task``, because that await raises
        CancelledError for two reasons that cannot be told apart afterwards: the task just
        cancelled has died, which is what this method is for, or the CALLER is itself being
        cancelled - cancelling a task that is awaiting another task is delivered THROUGH that
        child. Reading the second as the first leaves the caller alive after its own cancellation:
        measured 2026-09-07, a stop that landed inside a station switch left the service's dialling
        worker running, so the ``finally`` that dissolves the zone waited for it for ever and the
        speakers would have been left in a zone whose master had gone. ``wait`` never re-raises
        what the awaited task raised, so the only cancellation that can arrive here is the
        caller's, and it is meant to.
        """
        # Before the cancel, and before the early return: a source with no task still owns a ring
        # somebody may be waiting on, and the waiter has to be woken either way.
        await self.ring.end()
        task = self._task
        if task is None:
            return
        task.cancel()
        await asyncio.wait({task})
        if task.cancelled():
            self.log("source", f"{self.station.url_id}: fetch task cancelled")
            return
        ended = task.exception()
        if ended is not None:
            self.log("source", f"{self.station.url_id}: fetch task ended with {ended!r}")

    async def _run(self, clock_now_us: Clock) -> None:
        backoff = 1.0
        while True:
            started = time.monotonic()
            try:
                await self._fetch_once(clock_now_us)
            except asyncio.CancelledError:
                raise
            except GuardRefusedError as refused:
                # The same rule refuses the same address again, so a retry only repeats the line.
                # The ring is ended so whoever waits for bytes hears at once that none will come.
                url_id = self.station.url_id
                self.log(
                    "source", f"url_id={url_id} refused by the guard ({refused.refusal}): {refused}; not fetched again"
                )
                await self.ring.end()
                return
            except Exception as exc:  # noqa: BLE001 - a live stream drops; reconnect with backoff
                self.log("source", f"url_id={self.station.url_id} fetch failed: {exc!r}")
            # A stream that ended quickly is a broken one, not a finished one: keep backing off.
            if time.monotonic() - started < _EARLY_END_SECONDS:
                self.log("source", f"url_id={self.station.url_id} ended early; retry in {backoff:.0f}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            else:
                backoff = 1.0

    async def _fetch_once(self, clock_now_us: Clock) -> None:
        # Every deadline here is asyncio's, never httpx's: an anyio deadline that fires on the same
        # turn as a stop takes the stop for its own timeout, the loop above reconnects, and the stop
        # waits for ever (adapters/http_client.py says how).
        headers = dict(FETCH_HEADERS)
        if self.station.public_only:
            opened = guarded_client(headers=headers, guard=self.guard)
        else:
            opened = client_without_deadline(follow_redirects=True, headers=headers)
        async with opened as client:
            async with asyncio.timeout(ANSWER_TIMEOUT_S):
                # The station keeps the location as it was given; only this fetch sees it completed.
                location = await self._locations.absolute(self.station.playback_url)
            try:
                async with asyncio.timeout(ANSWER_TIMEOUT_S):
                    url = await resolve_stream_url(client, location, self.log)
                async with asyncio.timeout(ANSWER_TIMEOUT_S):
                    resp = await client.send(client.build_request("GET", url), stream=True)
            except (httpx.HTTPError, TimeoutError):
                # Before a byte came back, so the base it was completed against is suspect: the
                # reconnect asks the registry again rather than the same place for ever.
                self._locations.forget(location)
                raise
            try:
                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError:
                    self._locations.forget(location)
                    raise
                refuse_an_encoded_body(resp)
                self.content_type = resp.headers.get("content-type", "")
                self.log(
                    "source", f"url_id={self.station.url_id} {resp.status_code} {self.content_type} from {resp.url}"
                )
                await self._pump(resp.aiter_bytes(8192), clock_now_us)
            finally:
                await resp.aclose()

    async def _pump(self, chunks: AsyncIterator[bytes], clock_now_us: Clock) -> None:
        """Move the stream into the ring, each chunk within the read deadline, until it ends."""
        last_report = time.monotonic()
        while True:
            async with asyncio.timeout(self.read_timeout_s):
                chunk = await anext(chunks, None)
            if chunk is None:
                break
            if self.t0_us is None:
                self._first_bytes(chunk, clock_now_us)
            self.bytes_total += len(chunk)
            await self.ring.append(chunk)
            if time.monotonic() - last_report >= _FETCH_REPORT_INTERVAL_SECONDS:
                last_report = time.monotonic()
                ring = f"{self.ring.start_offset}..{self.ring.end_offset}"
                self.log("source", f"url_id={self.station.url_id} fetched {self.bytes_total} B, ring {ring}")
        self.log("source", f"url_id={self.station.url_id} stream ended after {self.bytes_total} B")

    def _first_bytes(self, chunk: bytes, clock_now_us: Clock) -> None:
        # Byte 0 is scheduled START_DELAY after it arrived: that delay IS the slaves' buffer against
        # the live edge. A real master has its own ~2 s of buffering before it plays, and its slaves
        # inherit that margin the same way.
        self.begin_at(clock_now_us() + START_DELAY_US)
        frame = find_frame(chunk, 0)
        head = (
            "no confirmed frame in the first chunk"
            if frame is None
            else "byte 0 is a frame start"
            if frame.start == 0
            else f"first frame start at byte {frame.start}"
        )
        self.log(
            "source",
            f"url_id={self.station.url_id} first bytes; t0_us={self.t0_us} (+{START_DELAY_US // 1000} ms); {head}",
        )


PLAYLIST_TYPES = frozenset(
    {
        ContentType.M3U,
        ContentType.APPLE_M3U,
        ContentType.PLS,
        ContentType.TEXT,
        ContentType.PLS_XML,
    }
)

PLAYLIST_SUFFIXES = (".m3u", ".m3u8", ".pls")
"""A station that serves a playlist under an audio content type is recognised by its URL instead."""

_PEEK_LIMIT = 65536
"""The most of a descriptor or a playlist that is read while following a station to its stream."""


class _AudioBlock(BaseModel):
    """The ``audio`` object of a playback descriptor. Only the stream URL is used."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    stream_url: str | None = Field(default=None, alias="streamUrl")


class PlaybackDescriptor(BaseModel):
    """The JSON the local service answers for a station's playback URL (REPORT.md S4).

    Parsed at the boundary rather than walked key by key. Every field is optional and unknown
    keys are ignored on purpose: a station's descriptor is whatever that station feels like
    sending, so this validates the shape it promises without refusing the ones it does not.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    audio: _AudioBlock | None = None

    @classmethod
    def parse(cls, text: str) -> PlaybackDescriptor | None:
        """The descriptor in ``text``, or None when it is not one this master can read."""
        try:
            return cls.model_validate_json(text)
        except ValidationError:
            return None

    def stream_url(self) -> str | None:
        """The URL that actually streams audio, or None when the descriptor names none."""
        if self.audio is None or not self.audio.stream_url:
            return None
        return self.audio.stream_url


def _looks_like_a_playlist(ctype: str, url: str) -> bool:
    """Whether this response is a playlist, by content type or by the URL's suffix."""
    return ctype in PLAYLIST_TYPES or url.lower().endswith(PLAYLIST_SUFFIXES)


async def resolve_stream_url(client: httpx.AsyncClient, playback_url: str, log: LogFn, hops: int = 3) -> str:
    """Turn the local service's playback URL into the URL that actually streams audio.

    The speakers' LOCAL_INTERNET_RADIO source asks the service for a JSON descriptor
    (``{"audio": {"streamUrl": ...}}``) and fetches the stream itself; a station may then hand out
    an .m3u/.pls playlist whose first absolute http or https entry is the stream. This follows
    both, a few hops at most; a playlist naming no such entry names nothing, and a descriptor whose
    ``streamUrl`` is no such address is itself taken as the stream.
    """
    url = playback_url
    for _ in range(hops):
        ctype, text = await _peek(client, url)
        following = _next_hop(ctype, text, url, log)
        if following is None:
            return url
        url = following
    return url


def _next_hop(ctype: str, text: str, url: str, log: LogFn) -> str | None:
    """Where one peeked answer points next, or None when ``url`` itself is the stream."""
    if ctype == ContentType.JSON:
        descriptor = PlaybackDescriptor.parse(text)
        if descriptor is None:
            # A descriptor that will not parse is not a broken connection, so there is
            # nothing for the fetch loop's backoff to retry: say so, and try the playback
            # URL as the stream rather than failing the station outright.
            log("source", f"playback descriptor at {url} did not parse; using it as the stream")
            return None
        named = descriptor.stream_url()
        if named is not None and not _is_a_stream_address(named):
            # Asking for it would fail inside httpx in ways no caller expects (urllib's cookie code
            # raises a plain ValueError for a URL with no scheme), so it is treated like a
            # descriptor that does not parse.
            log("source", f"playback descriptor at {url} names {named!r}, no stream address; using it as the stream")
            return None
        following = named or url
        log("source", f"playback descriptor -> {following}")
        return following
    if _looks_like_a_playlist(ctype, url):
        following = _first_stream_entry(text)
        if following is not None:
            log("source", f"playlist -> {following}")
            return following
    return None


def _first_stream_entry(text: str) -> str | None:
    """The playlist's first entry that is an absolute http or https URL with a host and a usable port, or None.

    An entry is a line that is not a ``#`` comment, or the value of a ``.pls`` ``FileN=`` line. Each
    is parsed the way the request for it would parse it, so a line that merely holds ``http`` (a
    ``<meta http-equiv>`` of a web page answered under a playlist address, a ``TitleN=`` naming
    one) is never asked for: httpx reads such a line as a relative URL, and urllib's cookie code
    then raises a plain ValueError when the client holds a cookie.
    """
    for line in text.splitlines():
        entry = line.strip()
        if entry.startswith("#"):
            continue
        key, equals, value = entry.partition("=")
        if equals and key.lower().startswith("file"):
            entry = value.strip()
        if _is_a_stream_address(entry):
            return entry
    return None


def _is_a_stream_address(entry: str) -> bool:
    """Whether ``entry`` is an absolute http or https URL naming a host, on its scheme's port or a usable one."""
    parsed = readable_url(entry)
    if parsed is None:
        return False
    usable_port = parsed.port is None or is_a_usable_port(parsed.port)
    return parsed.scheme in {"http", "https"} and bool(parsed.host) and usable_port


def readable_url(text: str) -> httpx.URL | None:
    """``text`` as httpx reads a URL, its host included, or None when httpx cannot read it.

    httpx refuses most of what it cannot read with ``httpx.InvalidURL``, but it decodes a host whose
    first label starts ``xn--`` only when the host is read, and idna then raises ``IDNAError`` for
    one that is no valid A-label: a ``UnicodeError``, which no caller of httpx expects. Both mean
    the text names no address. A ``ValueError`` of any other kind is a defect, not an address that
    cannot be read, so it is not caught here.
    """
    try:
        parsed = httpx.URL(text)
        _ = parsed.host
    except (httpx.InvalidURL, UnicodeError):
        return None
    return parsed


def media_type(response: httpx.Response) -> str:
    """The media type an answer names, lower case, without its parameters."""
    return response.headers.get("content-type", "").split(";")[0].strip().lower()


def _worth_reading(ctype: str, url: str) -> bool:
    """Whether an answer may point elsewhere (a descriptor or a playlist), so its body is read."""
    return ctype == ContentType.JSON or _looks_like_a_playlist(ctype, url)


async def _read_text(response: httpx.Response, limit: int) -> str:
    """At most ``limit`` body bytes as text; a live stream never ends, so never read it whole."""
    buf = bytearray()
    async for chunk in response.aiter_bytes(8192):
        buf += chunk
        if len(buf) >= limit:
            break
    return buf.decode("utf-8", "replace")


async def _peek(client: httpx.AsyncClient, url: str, limit: int = _PEEK_LIMIT) -> tuple[str, str]:
    """Content type plus at most ``limit`` body bytes; a live stream never ends, so never read it whole."""
    async with client.stream("GET", url) as resp:
        ctype = media_type(resp)
        if not _worth_reading(ctype, url):
            return ctype, ""
        refuse_an_encoded_body(resp)
        return ctype, await _read_text(resp, limit)


@dataclass(frozen=True, slots=True)
class Hop:
    """One answer on the way to a stream: where it was asked, what it called itself, and what was read of it.

    ``url`` is the address asked; httpx follows redirects inside one hop. ``text`` is empty for an
    answer that was not read as a descriptor or a playlist.
    """

    url: str
    content_type: str
    text: str = ""


@dataclass(frozen=True, slots=True)
class OpenedStream:
    """The stream's own answer, still open and unread, and every hop that led to it, in order."""

    response: httpx.Response
    hops: tuple[Hop, ...]


@asynccontextmanager
async def open_stream(
    client: httpx.AsyncClient,
    playback_url: str,
    log: LogFn,
    hops: int = 3,
    *,
    examine: Callable[[Hop], None] | None = None,
) -> AsyncGenerator[OpenedStream]:
    """``resolve_stream_url``'s resolution, with the stream's answer kept open for the caller to read.

    Each hop is decided by the same ``_next_hop``, so a URL resolves to the same stream either way.
    The difference is the last request: an answer that is neither a descriptor nor a playlist IS the
    stream, and it is handed over as it is rather than closed and asked for again. So is an answer
    that is no success (a 404, a 503): its body is the server's error page, never a descriptor or a
    playlist to follow, and the same address asked again answers the same. Only when the stream's
    address was read as text on the way (a descriptor that will not parse, a playlist naming
    nothing, the hop limit reached) is it asked for once more.

    ``examine`` sees every hop that was read as text before the address it names is asked for, so
    a caller that refuses what it reads (by raising) stops the resolution before the next request.

    A successful answer whose body is content-encoded raises :class:`EncodedAnswerError` before
    any of it is read or handed over (:func:`refuse_an_encoded_body`). An error answer's body is
    read by nobody, so its coding is not asked about.
    """
    url = playback_url
    seen: list[Hop] = []
    for _ in range(hops):
        async with client.stream("GET", url) as resp:
            ctype = media_type(resp)
            if resp.is_success:
                refuse_an_encoded_body(resp)
            if not resp.is_success or not _worth_reading(ctype, url):
                seen.append(Hop(url=url, content_type=ctype))
                yield OpenedStream(response=resp, hops=tuple(seen))
                return
            text = await _read_text(resp, _PEEK_LIMIT)
        hop = Hop(url=url, content_type=ctype, text=text)
        seen.append(hop)
        if examine is not None:
            examine(hop)
        following = _next_hop(ctype, text, url, log)
        if following is None:
            break
        url = following
    async with client.stream("GET", url) as resp:
        if resp.is_success:
            refuse_an_encoded_body(resp)
        seen.append(Hop(url=url, content_type=media_type(resp)))
        yield OpenedStream(response=resp, hops=tuple(seen))
