"""radio-browser.info, read one page at a time in vote order, and each row screened before it is checked.

The night needs every station with at least ``country_floor`` votes. radio-browser's search sorts by
votes, so the curator pages ``/json/stations/search?order=votes&reverse=true&hidebroken=true`` and
stops at the first page whose last READABLE row is below the floor: one stream covers every style
and every country, and the night reads no further than it needs. A page is the only thing held,
and it is held under a byte limit (``MAX_BYTES_PER_STATION`` per station asked for).

Each row is parsed once, into ``RadioBrowserStation``, as it leaves its page. A row that does not
parse is yielded as ``NightReason.MALFORMED``, to be counted, and never decides where the paging
stops: an unreadable row says nothing about the votes behind it.

A pass reads one mirror from its first page to its last. A page that fails - refused, a 5xx, a
body that is not a JSON list, too big, too slow, a full page of stations the pass already read (a
mirror ignoring the offset), or a page past ``max_pages`` - ends the pass, and after a pause the next mirror
reads a new pass from the first page (the caller is told, so it discards what the broken pass
gave), up to ``attempts`` passes; then the night stops with ``SourceUnavailableError`` and changes
nothing. The pause is ``retry_pause_s``, or longer when a mirror answered 429 or 503 with a
``Retry-After``, but never longer than ``page_timeout_s``.

Which mirrors: ``discover_mirrors`` asks DNS for radio-browser's servers at the start of a night,
the way radio-browser asks its clients to, and the configured ``mirrors`` are the fallback when it
finds none.

radio-browser asks its clients to "send a speaking http agent string", so every request carries
``soundtouch-zonemaster-stations/<version>``.

``screen`` turns one parsed row into a ``Candidate`` or the ``NightReason`` it is dropped for. The URL
kept is the station's own (``url``), which may be a playlist: the house resolves it the same way
the check does, so the address stays right when the playlist's target moves. A URL whose host is
a literal private or local address is dropped as ``PRIVATE_ADDRESS`` (a DNS name is judged when
the check connects); one whose host is a DNS name no resolver can ask for (an empty label, a label
over 63 characters, a name over 253) is dropped as ``INVALID_HOST``, and so is a URL the line format
accepts but httpx cannot read (an ``xn--`` label that is no valid IDNA A-label: httpx decodes the
host of every request). A homepage or favicon the
library cannot hold (no scheme, ``javascript:``, ``data:``), or one on a home-network host (a literal
address that is not global, ``localhost``, ``.local``, ``.lan``, ``.internal``, ``.home.arpa``:
``names_a_home_network_host``), is left empty: it is only shown, so it is no reason to lose the
station.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Literal, cast

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from stations_model import Candidate, NightReason, meets_bitrate, qualifies, source_codec, split_tags

from soundtouch_zonemaster.__init__conf__ import version
from soundtouch_zonemaster.adapters.files.station_line import (
    is_web_address,
    names_a_home_network_host,
    names_a_non_public_host,
    names_an_invalid_dns_host,
)
from soundtouch_zonemaster.adapters.http_client import client_without_deadline
from soundtouch_zonemaster.adapters.soundtouch.source import readable_url

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

    from soundtouch_zonemaster.domain.enums import Codec

__all__ = [
    "DISCOVERY_NAME",
    "MAX_BYTES_PER_STATION",
    "USER_AGENT",
    "Floors",
    "Paging",
    "RadioBrowser",
    "RadioBrowserStation",
    "SourceRow",
    "SourceUnavailableError",
    "discover_mirrors",
    "radio_browser_client",
    "retry_after_s",
    "screen",
]

USER_AGENT = f"soundtouch-zonemaster-stations/{version}"

MAX_BYTES_PER_STATION = 8192
"""A page larger than this per station asked for is refused as garbage (a station row is about 1.2 KB)."""

_SEARCH = "/json/stations/search"
_HTTP_OK = 200
_COUNTRY = re.compile(r"[A-Z]{2}")


class SourceUnavailableError(RuntimeError):
    """No mirror answered a page within the attempts allowed."""


class RadioBrowserStation(BaseModel):
    """The part of a radio-browser station row the curator reads; every other field is ignored."""

    model_config = ConfigDict(extra="ignore")

    stationuuid: str
    name: str
    url: str
    codec: str = ""
    bitrate: int = 0
    hls: int = 0
    countrycode: str = ""
    tags: str = ""
    votes: int = 0
    homepage: str = ""
    favicon: str = ""


SourceRow = RadioBrowserStation | Literal[NightReason.MALFORMED]
"""One row as the source yields it: parsed, or the reason it could not be."""


def _parsed(row: object) -> SourceRow:
    try:
        return RadioBrowserStation.model_validate(row)
    except ValidationError:
        return NightReason.MALFORMED


def radio_browser_client() -> httpx.AsyncClient:
    """The client a night asks radio-browser with: its speaking agent string, no deadline of its own."""
    return client_without_deadline(headers={"User-Agent": USER_AGENT}, follow_redirects=True)


@dataclass(frozen=True, slots=True)
class Floors:
    """What a row must clear before it is worth a stream check."""

    country_floor: int
    mp3_floor_kbps: int
    aac_floor_kbps: int


@dataclass(frozen=True, slots=True)
class Paging:
    """How radio-browser is asked: which mirrors, how much at a time, how often, and how long each page may take."""

    mirrors: tuple[str, ...]
    page_size: int
    attempts: int
    retry_pause_s: float
    page_timeout_s: float
    max_pages: int
    """The most pages one pass may read; a pass that needs more is broken, like a page that fails."""


def _verdict(station: RadioBrowserStation, floors: Floors) -> Codec | NightReason:
    """The first rule the row fails, in the order checked; the codec it claims when it fails none."""
    codec = source_codec(station.codec)
    if station.hls:
        return NightReason.HLS
    if codec is None:
        return NightReason.CODEC
    rules = (
        (qualifies(station.votes, country_floor=floors.country_floor), NightReason.VOTES),
        (
            meets_bitrate(
                codec, station.bitrate, mp3_floor_kbps=floors.mp3_floor_kbps, aac_floor_kbps=floors.aac_floor_kbps
            ),
            NightReason.BITRATE,
        ),
        (_COUNTRY.fullmatch(station.countrycode.strip().upper()) is not None, NightReason.COUNTRY),
    )
    return next((reason for passed, reason in rules if not passed), codec)


def _shown(address: str) -> str:
    """A homepage or favicon as the library may hold it: the address, or empty when it is none or is on a home network.

    A phone shows these, so one on someone's own network would have a phone ask its own LAN for it.
    """
    stripped = address.strip()
    return stripped if is_web_address(stripped) and not names_a_home_network_host(stripped) else ""


def screen(station: RadioBrowserStation, floors: Floors) -> Candidate | NightReason:
    """One parsed row as a candidate for the stream check, or the reason it is dropped, in the order checked."""
    verdict = _verdict(station, floors)
    if isinstance(verdict, NightReason):
        return verdict
    url = station.url.strip()
    if names_a_non_public_host(url):
        return NightReason.PRIVATE_ADDRESS
    if names_an_invalid_dns_host(url):
        return NightReason.INVALID_HOST
    try:
        candidate = Candidate(
            id=station.stationuuid.strip(),
            name=station.name.strip(),
            url=url,
            claimed_codec=verdict,
            bitrate=station.bitrate,
            country=station.countrycode.strip().upper(),
            tags=split_tags(station.tags),
            votes=station.votes,
            homepage=_shown(station.homepage),
            favicon=_shown(station.favicon),
        )
    except ValidationError:
        return NightReason.MALFORMED
    if readable_url(url) is None:
        # Asked only of an address the line format accepts, so a URL it refuses keeps MALFORMED
        # (httpx also refuses one over 65536 characters). What is left is a host httpx cannot
        # decode: an xn-- label that is no valid A-label, which no request can be made to.
        return NightReason.INVALID_HOST
    return candidate


class _PageError(Exception):
    """One attempt at one page failed; the message says how, ``retry_after_s`` what the mirror asked."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class _PassError(Exception):
    """A pass broke at ``offset``; ``cause`` is how its page failed."""

    def __init__(self, offset: int, cause: Exception) -> None:
        super().__init__(f"offset {offset}: {cause}")
        self.offset = offset
        self.cause = cause


_BUSY = frozenset({429, 503})
"""The statuses whose ``Retry-After`` is honoured (RFC 9110 section 10.2.3, RFC 6585 section 4)."""

_DELTA_SECONDS = re.compile(r"[0-9]{1,12}")


def retry_after_s(value: str | None, *, now: datetime) -> float | None:
    """The seconds a ``Retry-After`` header asks for: whole seconds or an HTTP date; None when unreadable."""
    if value is None:
        return None
    text = value.strip()
    if _DELTA_SECONDS.fullmatch(text):
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


class RadioBrowser:
    """radio-browser's vote-ordered station list, page by page, across mirrors."""

    def __init__(
        self, client: httpx.AsyncClient, paging: Paging, *, pause: Callable[[float], Awaitable[None]] = asyncio.sleep
    ) -> None:
        """``pause`` waits between attempts; a test hands in one that records instead of sleeping."""
        self._client = client
        self._mirrors = tuple(m.rstrip("/") for m in paging.mirrors)
        self._page_size = paging.page_size
        self._attempts = paging.attempts
        self._retry_pause_s = paging.retry_pause_s
        self._page_timeout_s = paging.page_timeout_s
        self._max_pages = paging.max_pages
        self._pause = pause
        self.pages = 0
        self.retries = 0

    async def stations(self, *, min_votes: int, on_restart: Callable[[], None]) -> AsyncGenerator[SourceRow]:
        """Every row of one whole pass over one mirror, most votes first; ``on_restart`` when a pass is begun again.

        A pass is read from one mirror, from its first page: two mirrors can order stations of
        equal votes differently, so a pass continued on another mirror could skip some and repeat
        others. A page that fails ends the pass, and after a pause the next mirror starts a new one
        from the first page, up to ``attempts`` passes. ``on_restart`` is called before each new
        pass, so the caller throws away every row the broken pass yielded.
        """
        failures: list[str] = []
        wait_s = self._retry_pause_s
        for attempt in range(self._attempts):
            if attempt:
                self.retries += 1
                on_restart()
                await self._pause(wait_s)
            mirror = self._mirrors[attempt % len(self._mirrors)]
            try:
                async for parsed in self._pass(mirror, min_votes=min_votes):
                    yield parsed
            except _PassError as broken:
                failures.append(f"{mirror} at offset {broken.offset}: {type(broken.cause).__name__}: {broken.cause}")
                wait_s = self._wait_after(broken.cause)
            else:
                return
        message = f"no radio-browser mirror finished a pass in {self._attempts} attempts: " + "; ".join(failures)
        raise SourceUnavailableError(message)

    async def _pass(self, mirror: str, *, min_votes: int) -> AsyncGenerator[SourceRow]:
        """One mirror's rows down to ``min_votes`` and the rest of the page they end on.

        A full page goes on to the next unless its last readable row is below ``min_votes``; a full
        page with no readable row at all goes on as well.

        Two things break a pass as a failing page does (``_PassError``, so the next mirror begins
        one): a full page whose readable rows are all stations this pass has already read - a mirror,
        or a cache in front of one, that ignores the offset answers the same page for ever - and a
        pass that would read more than ``max_pages`` pages. ``read`` holds one ``stationuuid`` string
        per distinct station the pass has read, so it is bounded by what the pass reads: at most
        ``max_pages`` times ``page_size``, and in practice the stations down to ``min_votes``.
        """
        read: set[str] = set()
        for number in range(self._max_pages):
            offset = number * self._page_size
            try:
                page = await self._fetch(mirror, offset)
            except (_PageError, httpx.HTTPError, TimeoutError) as exc:
                raise _PassError(offset, exc) from exc
            self.pages += 1
            last_votes: int | None = None
            fresh = 0
            for raw in page:
                parsed = _parsed(raw)
                if isinstance(parsed, RadioBrowserStation):
                    last_votes = parsed.votes
                    fresh += parsed.stationuuid not in read
                    read.add(parsed.stationuuid)
                yield parsed
            if len(page) < self._page_size or (last_votes is not None and last_votes < min_votes):
                return
            if last_votes is not None and not fresh:
                message = "a full page holds no station the pass has not read: the mirror ignores the offset"
                raise _PassError(offset, _PageError(message))
        message = f"the pass needs more than {self._max_pages} pages (curate.max_pages)"
        raise _PassError(self._max_pages * self._page_size, _PageError(message))

    def _wait_after(self, failure: Exception) -> float:
        """The pause before the next try: the retry pause, longer when a busy mirror asked, at most a page's time."""
        asked = failure.retry_after_s if isinstance(failure, _PageError) else None
        if asked is None:
            return self._retry_pause_s
        return max(self._retry_pause_s, min(asked, self._page_timeout_s))

    async def _fetch(self, mirror: str, offset: int) -> list[object]:
        params = {
            "order": "votes",
            "reverse": "true",
            "hidebroken": "true",
            "limit": str(self._page_size),
            "offset": str(offset),
        }
        cap = self._page_size * MAX_BYTES_PER_STATION
        async with (
            asyncio.timeout(self._page_timeout_s),
            self._client.stream("GET", mirror + _SEARCH, params=params) as r,
        ):
            if r.status_code != _HTTP_OK:
                message = f"HTTP {r.status_code}"
                asked = (
                    retry_after_s(r.headers.get("retry-after"), now=datetime.now(UTC))
                    if r.status_code in _BUSY
                    else None
                )
                raise _PageError(message, retry_after_s=asked)
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > cap:
                    message = f"page larger than {cap} bytes"
                    raise _PageError(message)
        try:
            page: object = json.loads(body)
        except ValueError as exc:
            message = f"not JSON ({exc})"
            raise _PageError(message) from None
        if not isinstance(page, list):
            message = f"not a list but {type(page).__name__}"
            raise _PageError(message)
        return cast("list[object]", page)


DISCOVERY_NAME = "all.api.radio-browser.info"
"""The name every radio-browser server answers under; each address's reverse name is one server."""

_SERVER_SUFFIX = ".api.radio-browser.info"


async def _addresses(name: str) -> tuple[str, ...]:
    infos = await asyncio.get_running_loop().getaddrinfo(name, 443, type=socket.SOCK_STREAM)
    return tuple(dict.fromkeys(str(info[4][0]) for info in infos))


async def _name_of(address: str) -> str:
    host, _port = await asyncio.get_running_loop().getnameinfo((address, 0), socket.NI_NAMEREQD)
    return host


async def _server_name(address: str, reverse: Callable[[str], Awaitable[str]]) -> str | None:
    try:
        name = (await reverse(address)).lower().removesuffix(".")
    except OSError:
        return None
    if not name.endswith(_SERVER_SUFFIX) or not is_web_address(f"https://{name}"):
        return None
    return name


async def discover_mirrors(
    *,
    name: str = DISCOVERY_NAME,
    lookup: Callable[[str], Awaitable[Sequence[str]]] = _addresses,
    reverse: Callable[[str], Awaitable[str]] = _name_of,
    shuffle: Callable[[list[str]], None] = random.shuffle,
) -> tuple[str, ...]:
    """radio-browser's servers as DNS lists them today, each once, in shuffled order; empty when it cannot tell.

    radio-browser asks its clients to find its servers this way, rather than to keep a list: the
    addresses of ``all.api.radio-browser.info``, each named by its reverse lookup. Only a name under
    ``api.radio-browser.info`` is kept, so a reverse record pointing elsewhere sends nobody there.
    The caller bounds how long it may take and falls back to its configured mirrors on nothing.
    """
    try:
        addresses = await lookup(name)
    except OSError:
        return ()
    found = await asyncio.gather(*(_server_name(address, reverse) for address in addresses))
    servers = [f"https://{server}" for server in dict.fromkeys(n for n in found if n is not None)]
    shuffle(servers)
    return tuple(servers)
