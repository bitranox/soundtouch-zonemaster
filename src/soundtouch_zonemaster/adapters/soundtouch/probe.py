"""Whether a library station gives audio now: the question asked BEFORE the zone is switched to it.

A library station is somebody else's server, chosen from a catalogue a night ago, so it may have
gone quiet since. The master's own fetch cannot answer the question: it waits up to ten seconds for
a first byte and then plays whatever comes, and it switches every speaker on the way. So the house
asks first, through the same guard the fetch uses (``adapters/netguard.py``), the same headers and
the same playlist and descriptor resolution (``open_stream``), and hears audio only when the
master's own frame parser confirms an MP3 or ADTS frame in what arrived.

Everything happens inside one deadline, resolution included, and at most :data:`PROBE_READ_CAP`
bytes are read: a station that sends a web page or a stream of noise is not read for ever, and a
station that stalls ends at the deadline. HLS is refused on every hop, as the curator refuses it,
because the house does not play it. Nothing here raises: every way a station fails is a verdict.
"""

import asyncio
import string
from typing import TYPE_CHECKING, Any, Final

import httpx

from ...application.ports import ProbeVerdict
from ...domain.frames import SCAN_LIMIT, FrameScan, find_frame
from ..netguard import DEFAULT_GUARD, AddressGuard, GuardRefusedError, guarded_client
from .source import FETCH_HEADERS, media_type, open_stream

if TYPE_CHECKING:
    from collections.abc import Callable

    from ...domain.enums import Codec
    from ...domain.logfn import LogFn
    from .source import Hop

__all__ = [
    "HLS_TYPES",
    "PROBE_READ_CAP",
    "AudioProbe",
    "HeadWatch",
    "audio_codec",
    "head_verdict",
    "holds_hls",
    "probe",
]

PROBE_READ_CAP: Final = 64 * 1024
"""The most a probe reads of one station. An MP3 frame at 320 kbit/s is about 1 KB and an ADTS frame
smaller, so a station whose first 64 KiB hold no frame is not one the master can play."""

HLS_TYPES: Final = frozenset({"application/vnd.apple.mpegurl", "application/x-mpegurl"})
"""The content types HLS is served under: RFC 8216's, and the older name still in use."""

_BEFORE_A_PLAYLIST: Final = chr(0xFEFF) + string.whitespace
"""What may stand before ``#EXTM3U`` and still be read past: a byte order mark, and white space."""

_HTTP_OK: Final = 200

_PLAYLIST_TAG: Final = b"#EXTM3U"
_HLS_TAG: Final = b"#EXT-X-"
_BOM: Final = chr(0xFEFF).encode()
_SPACE: Final = frozenset(string.whitespace.encode())
"""``_BEFORE_A_PLAYLIST`` as bytes: UTF-8 keeps every ASCII byte as itself, even beside a broken sequence."""


class _HlsError(Exception):
    """A hop is HLS; the probe ends before the next request."""


def holds_hls(text: str) -> bool:
    """Whether ``text`` reads as an HLS playlist: ``#EXTM3U`` first, and an HLS tag in it."""
    return text.lstrip(_BEFORE_A_PLAYLIST).startswith("#EXTM3U") and "#EXT-X-" in text


def audio_codec(data: bytes) -> Codec | None:
    """The codec of the first confirmed frame anywhere in ``data``, or None when it holds no audio."""
    # find_frame looks SCAN_LIMIT bytes past the offset it is given, so stepping by that much
    # covers every start position in a read longer than one scan.
    offset = 0
    while offset < len(data):
        frame = find_frame(data, offset)
        if frame is not None:
            return frame.codec
        offset += SCAN_LIMIT
    return None


async def _refuse_an_hls_address(request: httpx.Request) -> None:
    if request.url.path.lower().endswith(".m3u8"):
        message = f"{request.url} is an HLS playlist"
        raise _HlsError(message)


async def _refuse_an_hls_answer(response: httpx.Response) -> None:
    if media_type(response) in HLS_TYPES:
        message = f"{response.url} answers {media_type(response)}"
        raise _HlsError(message)


def _refuse_an_hls_hop(hop: Hop) -> None:
    if holds_hls(hop.text):
        message = f"{hop.url} is an HLS playlist"
        raise _HlsError(message)


class _PlaylistLead:
    """:func:`holds_hls` for a head that keeps growing, each byte looked at a bounded number of times.

    A head is HLS only when ``#EXTM3U`` leads it, after nothing but a byte order mark and white
    space. So the lead is decided once, and only a head it leads is searched further, from where
    the previous search ended (less the tag's own length, so a tag split across two chunks is found).
    """

    def __init__(self) -> None:
        self.examined = 0
        self._start = 0
        self._leads: bool | None = None
        self._searched = 0

    def holds_hls(self, head: bytearray) -> bool:
        if self._leads is None:
            self._leads = self._read_the_lead(head)
        if not self._leads:
            return False
        begin = max(self._start, self._searched - len(_HLS_TAG) + 1)
        self.examined += len(head) - begin
        self._searched = len(head)
        return head.find(_HLS_TAG, begin) != -1

    def _read_the_lead(self, head: bytearray) -> bool | None:
        """Whether ``#EXTM3U`` leads; None while the bytes so far cannot tell."""
        while self._start < len(head):
            self.examined += 1
            if head[self._start] in _SPACE:
                self._start += 1
            elif head.startswith(_BOM, self._start):
                self._start += len(_BOM)
            else:
                break
        rest = bytes(head[self._start : self._start + len(_PLAYLIST_TAG)])
        if len(rest) == len(_PLAYLIST_TAG):
            return rest == _PLAYLIST_TAG
        if _PLAYLIST_TAG.startswith(rest) or _BOM.startswith(rest):
            return None
        return False


class HeadWatch:
    """What a station's first bytes say so far, fed one chunk at a time as they arrive.

    The probe reads on the loop that also times the zone and serves its frames, so the work per
    chunk is bounded by the chunk, never by what was read before it: a station that trickles its
    bytes in small segments would otherwise cost a slice of the loop growing with every segment, up
    to the deadline. ``examined`` counts the positions looked at, which is what a test of that reads.
    """

    def __init__(self) -> None:
        self._head = bytearray()
        self._frames = FrameScan()
        self._lead = _PlaylistLead()

    @property
    def examined(self) -> int:
        return self._frames.examined + self._lead.examined

    @property
    def full(self) -> bool:
        """Whether :data:`PROBE_READ_CAP` bytes have been read; nothing past them is."""
        return len(self._head) >= PROBE_READ_CAP

    def feed(self, chunk: bytes) -> ProbeVerdict | None:
        """HLS or AUDIO once the head shows it, None while it shows neither; HLS is asked first."""
        self._head += chunk[: PROBE_READ_CAP - len(self._head)]
        if self._lead.holds_hls(self._head):
            return ProbeVerdict.HLS
        if self._frames.found(self._head) is not None:
            return ProbeVerdict.AUDIO
        return None


async def head_verdict(response: httpx.Response) -> ProbeVerdict:
    """Read until a frame is confirmed, the cap is reached, or the stream ends."""
    if response.status_code != _HTTP_OK:
        return ProbeVerdict.UNREACHABLE
    watch = HeadWatch()
    async for chunk in response.aiter_bytes():
        verdict = watch.feed(chunk)
        if verdict is not None:
            return verdict
        if watch.full:
            break
    return ProbeVerdict.NO_AUDIO


def _quiet(_kind: str, _text: str) -> None:
    """``open_stream`` narrates each hop; a probe is judged by its verdict, which the caller says."""


async def probe(url: str, *, deadline_s: float, log: LogFn, guard: AddressGuard = DEFAULT_GUARD) -> ProbeVerdict:
    """Whether ``url`` gives audio within ``deadline_s``, fetched only from where ``guard`` allows.

    ``log`` hears why a station was refused or could not be reached, in one line; the verdict alone
    says the rest. The address is logged escaped: it is written as the data repo has it, and may hold
    a character that acts on a terminal or ends the line.
    """
    hooks: dict[str, list[Callable[..., Any]]] = {
        "request": [_refuse_an_hls_address],
        "response": [_refuse_an_hls_answer],
    }
    try:
        async with (
            asyncio.timeout(deadline_s),
            guarded_client(headers=dict(FETCH_HEADERS), guard=guard, event_hooks=hooks) as client,
            open_stream(client, url, _quiet, examine=_refuse_an_hls_hop) as opened,
        ):
            return await head_verdict(opened.response)
    except TimeoutError:
        return ProbeVerdict.TIMEOUT
    except GuardRefusedError as refused:
        log("probe", f"{url!r}: refused by the guard ({refused.refusal}): {refused}")
        return ProbeVerdict.REFUSED
    except _HlsError:
        return ProbeVerdict.HLS
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        # UnicodeError: idna raises it (not httpx.InvalidURL) for an xn-- label that is no valid
        # A-label, in any hop's address. Not ValueError at large: any other one is a defect.
        log("probe", f"{url!r}: {exc!r}")
        return ProbeVerdict.UNREACHABLE


class AudioProbe:
    """:func:`probe` as the service's port: built once with the narration, asked once per station."""

    def __init__(self, *, log: LogFn, guard: AddressGuard = DEFAULT_GUARD) -> None:
        self._log = log
        self._guard = guard

    async def __call__(self, url: str, *, deadline_s: float) -> ProbeVerdict:
        return await probe(url, deadline_s=deadline_s, log=self._log, guard=self._guard)
