"""The audio probe: whether a library station gives audio now, asked before the zone is switched to it.

Every station is a fake on the loopback (``fake_stations``), reached by name through
``loopback_resolver`` and a policy that allows the loopback; the production policy refuses it, which
is what the refusal tests keep. Each wait is bounded by the probe's own deadline, and the tests that
say how long a probe took assert the elapsed time, not only the verdict: a probe that read a stream
of noise until its deadline answers the same word as one that stopped at its read cap.
"""

import time
import tracemalloc
from typing import TYPE_CHECKING

import httpx
import pytest
from fake_stations import (
    AAC,
    LOOPBACK,
    MP3,
    STATIONS_NAME,
    gzip_bomb,
    loopback_resolver,
    refused_url,
    serve_stations,
)

from soundtouch_zonemaster.adapters.netguard import AddressGuard
from soundtouch_zonemaster.adapters.soundtouch.probe import (
    PROBE_READ_CAP,
    AudioProbe,
    HeadWatch,
    audio_codec,
    head_verdict,
    probe,
)
from soundtouch_zonemaster.application.ports import ProbeVerdict

if TYPE_CHECKING:
    import ipaddress
    from collections.abc import AsyncIterator


def _loopback_allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address == LOOPBACK


ON_THE_LOOPBACK = AddressGuard(resolve=loopback_resolver(), allows=_loopback_allowed)
PUBLIC_ONLY = AddressGuard(resolve=loopback_resolver())


async def _probe(
    url: str, *, deadline_s: float = 3.0, guard: AddressGuard = ON_THE_LOOPBACK
) -> tuple[ProbeVerdict, float, list[str]]:
    lines: list[str] = []
    started = time.monotonic()
    verdict = await probe(
        url, deadline_s=deadline_s, log=lambda kind, text: lines.append(f"{kind} {text}"), guard=guard
    )
    return verdict, time.monotonic() - started, lines


@pytest.mark.parametrize("path", ["/mp3", "/aac", "/moved", "/list.pls"])
async def test_a_station_that_streams_at_once_gives_audio(path: str) -> None:
    with serve_stations() as stations:
        verdict, elapsed, _lines = await _probe(stations.url(path))
    assert verdict is ProbeVerdict.AUDIO
    assert elapsed < 1.0


async def test_a_station_that_stalls_before_its_first_frame_runs_out_of_time_at_the_deadline() -> None:
    with serve_stations() as stations:
        stations.late_s = 2.0
        verdict, elapsed, _lines = await _probe(stations.url("/late-mp3"), deadline_s=0.5)
    assert verdict is ProbeVerdict.TIMEOUT
    assert 0.5 <= elapsed < 1.5


async def test_a_station_whose_first_frame_comes_inside_the_deadline_gives_audio() -> None:
    with serve_stations() as stations:
        stations.late_s = 1.0
        verdict, elapsed, _lines = await _probe(stations.url("/late-mp3"), deadline_s=3.0)
    assert verdict is ProbeVerdict.AUDIO
    assert 1.0 <= elapsed < 3.0


async def test_a_station_that_sends_a_little_audio_and_then_nothing_gives_audio_from_what_came() -> None:
    with serve_stations() as stations:
        verdict, elapsed, _lines = await _probe(stations.url("/stall"), deadline_s=2.0)
    assert verdict is ProbeVerdict.AUDIO
    assert elapsed < 1.0


async def test_a_web_page_is_no_audio() -> None:
    with serve_stations() as stations:
        verdict, _elapsed, _lines = await _probe(stations.url("/html"))
    assert verdict is ProbeVerdict.NO_AUDIO


async def test_every_request_of_a_probe_asks_for_the_body_unencoded() -> None:
    with serve_stations() as stations:
        verdict, _elapsed, _lines = await _probe(stations.url("/moved"))
    assert verdict is ProbeVerdict.AUDIO
    assert stations.accept_encodings == ["identity", "identity"]


async def test_an_encoded_answer_is_refused_rather_than_decoded() -> None:
    """Audio sent gzip-compressed would decode into frames; it is refused before a byte is decoded."""
    with serve_stations() as stations:
        verdict, _elapsed, lines = await _probe(stations.url("/gzip-mp3"))
    assert verdict is ProbeVerdict.UNREACHABLE
    assert any("Content-Encoding 'gzip'" in line for line in lines)


@pytest.mark.parametrize("path", ["/coded-none-mp3", "/coded-odd-mp3"])
async def test_audio_under_a_coding_httpx_does_not_decode_is_audio(path: str) -> None:
    """A bogus Content-Encoding inflates nothing: httpx hands the bytes over as sent, and they play."""
    with serve_stations() as stations:
        verdict, _elapsed, lines = await _probe(stations.url(path))
    assert verdict is ProbeVerdict.AUDIO, lines


@pytest.mark.parametrize("path", ["/gzip-bomb", "/gzip-bomb.m3u"])
async def test_a_small_compressed_answer_is_never_inflated(path: str) -> None:
    """About 64 KB of gzip inflates to 64 MiB; a cap applied after decoding bounds none of it."""
    gzip_bomb()  # built before the measurement, so the server's copy is not counted as the probe's
    with serve_stations() as stations:
        assert (await _probe(stations.url("/mp3")))[0] is ProbeVerdict.AUDIO  # first-run costs outside
        tracemalloc.start()
        try:
            verdict, _elapsed, _lines = await _probe(stations.url(path))
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert verdict is not ProbeVerdict.AUDIO
    assert peak < 8 * 1024 * 1024, f"{peak} bytes at the peak"


async def test_an_endless_stream_without_a_frame_is_read_only_up_to_the_cap() -> None:
    # Unbounded, the probe would read the noise until its deadline and answer TIMEOUT.
    assert PROBE_READ_CAP == 64 * 1024
    with serve_stations() as stations:
        verdict, elapsed, _lines = await _probe(stations.url("/noise"), deadline_s=5.0)
    assert verdict is ProbeVerdict.NO_AUDIO
    assert elapsed < 1.0


@pytest.mark.parametrize("path", ["/hls-type", "/to-m3u8", "/live.m3u", "/hls-as-audio"])
async def test_hls_is_refused_on_every_hop(path: str) -> None:
    with serve_stations() as stations:
        verdict, _elapsed, _lines = await _probe(stations.url(path))
    assert verdict is ProbeVerdict.HLS


async def test_a_redirect_to_a_private_address_is_refused_and_said_once() -> None:
    with serve_stations() as stations:
        verdict, _elapsed, lines = await _probe(stations.url("/to-loopback"))
    assert verdict is ProbeVerdict.REFUSED
    assert stations.asked == ["/to-loopback"]
    assert len(lines) == 1
    assert "private_address" in lines[0]


async def test_a_name_that_resolves_to_a_private_address_is_refused_before_anything_is_sent() -> None:
    with serve_stations() as stations:
        verdict, _elapsed, _lines = await _probe(stations.url("/mp3"), guard=PUBLIC_ONLY)
    assert verdict is ProbeVerdict.REFUSED
    assert stations.asked == []


@pytest.mark.parametrize("path", ["/missing", "/icy"])
async def test_a_station_that_answers_no_stream_is_unreachable(path: str) -> None:
    with serve_stations() as stations:
        verdict, _elapsed, lines = await _probe(stations.url(path))
    assert verdict is ProbeVerdict.UNREACHABLE
    assert len(lines) <= 1


@pytest.mark.parametrize("host", ["http://[", "http://127.0.0.1"], ids=["unreadable", "refused"])
async def test_an_address_is_logged_without_a_character_a_terminal_acts_on(host: str) -> None:
    address = f"{host}/" + "".join(map(chr, (0x85, 0x9B, 0x2028, 0x2029)))
    _verdict, _elapsed, lines = await _probe(address, guard=PUBLIC_ONLY)
    assert len(lines) == 1
    assert lines[0].isprintable(), ascii(lines[0])
    assert ascii(address)[1:-1] in lines[0]


async def test_a_station_nobody_answers_for_is_unreachable() -> None:
    verdict, elapsed, lines = await _probe(refused_url(host=STATIONS_NAME))
    assert verdict is ProbeVerdict.UNREACHABLE
    assert elapsed < 1.0
    assert len(lines) == 1


async def test_the_port_is_the_probe_with_its_guard_and_its_narration() -> None:
    lines: list[str] = []
    asked = AudioProbe(log=lambda kind, text: lines.append(f"{kind} {text}"), guard=ON_THE_LOOPBACK)
    refusing = AudioProbe(log=lambda kind, text: lines.append(f"{kind} {text}"), guard=PUBLIC_ONLY)
    with serve_stations() as stations:
        assert await asked(stations.url("/mp3"), deadline_s=3.0) is ProbeVerdict.AUDIO
        assert await refusing(stations.url("/mp3"), deadline_s=3.0) is ProbeVerdict.REFUSED
    assert [line.split(" ", 1)[0] for line in lines] == ["probe"]


async def test_a_station_that_answers_with_an_error_is_asked_once() -> None:
    """An error answer is no playlist to follow: read as one, it named nothing and was asked for again."""
    with serve_stations() as stations:
        verdict, _elapsed, _lines = await _probe(stations.url("/missing"))
    assert verdict is ProbeVerdict.UNREACHABLE
    assert stations.asked == ["/missing"]


# The probe reads a station chunk by chunk while the same loop serves the zone's clock and frames,
# so what it does per chunk must not grow with what it has read so far. A station trickling one TCP
# segment at a time would otherwise keep the loop busy in growing slices up to the deadline.

_N = 4096

_TRICKLED = {
    "zeros": bytes(_N),
    "white space": b" " * _N,
    "a playlist lead and no HLS tag": b"#EXTM3U\n" + b"x" * (_N - 8),
    "headers no frame follows": b"\xff\xfb\x90\x00" * (_N // 4),
}


@pytest.mark.parametrize("content", list(_TRICKLED.values()), ids=list(_TRICKLED))
def test_a_station_trickling_a_byte_at_a_time_is_looked_at_a_bounded_number_of_times_per_byte(
    content: bytes,
) -> None:
    assert audio_codec(content) is None, "the control: none of these holds a frame"
    watch = HeadWatch()
    for at in range(len(content)):
        assert watch.feed(content[at : at + 1]) is None
    # A constant per byte: the HLS search re-reads the tag's length less one at each chunk's seam.
    assert watch.examined <= 8 * len(content)


@pytest.mark.parametrize("size", [1, 7, 1460, PROBE_READ_CAP])
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (MP3[:20000], ProbeVerdict.AUDIO),
        (AAC[:20000], ProbeVerdict.AUDIO),
        (b"\xff\xfb\x90\x00" * 5000, None),
        (bytes(20000), None),
        (b"\xef\xbb\xbf \r\n#EXTM3U\n#EXT-X-VERSION:3\n", ProbeVerdict.HLS),
        (b"#EXTM3U\n" + b"y" * 9000 + b"#EXT-X-TARGETDURATION:6\n", ProbeVerdict.HLS),
        (b"#EXTM3U\nhttp://radio.example.net/live\n", None),
        (b"x#EXTM3U\n#EXT-X-VERSION:3\n", None),
    ],
    ids=["mp3", "aac", "false-headers", "zeros", "bom-hls", "late-tag-hls", "plain-m3u", "no-lead"],
)
def test_the_watch_answers_what_a_whole_read_answers_whatever_the_chunks(
    content: bytes, expected: ProbeVerdict | None, size: int
) -> None:
    watch = HeadWatch()
    said = {watch.feed(content[at : at + size]) for at in range(0, len(content), size)} - {None}
    assert said == ({expected} if expected is not None else set())


class _Trickle(httpx.AsyncByteStream):
    def __init__(self, data: bytes, size: int) -> None:
        self._data = data
        self._size = size

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for at in range(0, len(self._data), self._size):
            yield self._data[at : at + self._size]


async def _cpu_of_reading(data: bytes, size: int) -> float:
    best = float("inf")
    for _ in range(3):
        response = httpx.Response(200, stream=_Trickle(data, size))
        started = time.thread_time()
        assert await head_verdict(response) is ProbeVerdict.NO_AUDIO
        best = min(best, time.thread_time() - started)
    return best


async def test_reading_eight_times_the_bytes_costs_about_eight_times_the_work() -> None:
    """Linear is about 8x, a rescan of the whole head per chunk about 64x; the bound sits between."""
    small = await _cpu_of_reading(bytes(4096), 64)
    large = await _cpu_of_reading(bytes(8 * 4096), 64)
    assert large / max(small, 1e-6) < 24
