"""The stream check against real stations on the loopback, and the bound on how many run at once.

Every verdict here comes from a real HTTP exchange with ``fake_stations``: the repo's MP3 and AAC
fixtures, a web page, a redirect, a playlist, a stall, a refusal, a Shoutcast status line and HLS
in each of its disguises. The stations are reached under a DNS name through ``loopback_resolver``
and an address policy that allows the loopback; ``test_the_default_policy_refuses_the_loopback``
is the one place the production policy meets them. The deadline is judged by elapsed time,
because a verdict of ``timeout`` that took a minute would still read as one.
"""

from __future__ import annotations

import asyncio
import ipaddress
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fake_stations import (
    BAD_A_LABEL_HOST,
    BAD_HOST,
    IDNA_HOST,
    LONG_LABEL_HOST,
    LOOPBACK,
    MP3,
    OUT_OF_RANGE_PORT,
    STATIONS_NAME,
    loopback_resolver,
    refused_url,
    serve_stations,
)

from soundtouch_zonemaster.domain.enums import Codec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_check import (
    AddressGuard,
    CheckResult,
    HostGate,
    audio_codec,
    check_all,
    check_stream,
    resolve_host,
    stream_client,
)
from stations_model import NightReason

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

READ = 16 * 1024
LOOPBACK_ALLOWED = AddressGuard(resolve=loopback_resolver(), allows=lambda address: address.is_loopback)
"""How every test but the default-policy one reaches the stations: by name, the loopback allowed."""


async def _check(url: str, *, timeout_s: float = 5.0, guard: AddressGuard = LOOPBACK_ALLOWED) -> CheckResult:
    async with stream_client(concurrency=4, guard=guard) as client:
        return await check_stream(client, url, read_bytes=READ, timeout_s=timeout_s)


def _failed(reason: NightReason) -> CheckResult:
    return CheckResult(ok=False, codec=None, reason=reason)


async def test_an_encoded_answer_is_refused_rather_than_decoded() -> None:
    """The check asks for the body unencoded, as the house does, and refuses one sent compressed anyway."""
    with serve_stations() as stations:
        result = await _check(stations.url("/gzip-mp3"))
    assert result == _failed(NightReason.REFUSED)
    assert stations.accept_encodings == ["identity"]


@pytest.mark.parametrize(
    ("path", "codec"),
    [("/mp3", Codec.MP3), ("/aac", Codec.AAC), ("/moved", Codec.MP3), ("/list.pls", Codec.AAC)],
)
async def test_a_station_that_plays_passes_with_the_codec_its_bytes_hold(path: str, codec: Codec) -> None:
    with serve_stations() as stations:
        result = await _check(stations.url(path))
    assert result == CheckResult(ok=True, codec=codec, reason=NightReason.OK)


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/html", NightReason.NOT_AUDIO),
        ("/short", NightReason.ENDED),
        ("/missing", NightReason.HTTP_STATUS),
        ("/icy", NightReason.PROTOCOL),
    ],
)
async def test_a_station_that_does_not_play_fails_with_its_reason(path: str, reason: NightReason) -> None:
    with serve_stations() as stations:
        result = await _check(stations.url(path))
    assert result == _failed(reason)


async def test_a_station_that_answers_with_an_error_is_asked_once() -> None:
    with serve_stations() as stations:
        result = await _check(stations.url("/missing"))
    assert result == _failed(NightReason.HTTP_STATUS)
    assert stations.asked == ["/missing"], "an error page is no playlist to follow, nor asked for again"


async def test_a_station_that_answers_audio_at_once_is_asked_once() -> None:
    with serve_stations() as stations:
        result = await _check(stations.url("/mp3"))
    assert result.ok
    assert stations.asked == ["/mp3"], "the answer that is already audio is read; no second GET"


async def test_a_redirect_to_a_literal_loopback_address_is_refused_before_it_is_followed() -> None:
    with serve_stations() as stations:
        result = await _check(stations.url("/to-loopback"))
    assert result == _failed(NightReason.PRIVATE_ADDRESS)
    assert stations.asked == ["/to-loopback"], "nothing was fetched from the private address"


async def test_a_station_whose_literal_host_is_private_is_refused_without_a_connect() -> None:
    started = time.monotonic()
    result = await _check("http://192.0.2.3:8000/live")
    assert result == _failed(NightReason.PRIVATE_ADDRESS)
    assert time.monotonic() - started < 1.0


async def test_the_default_policy_refuses_the_loopback() -> None:
    with serve_stations() as stations:
        result = await _check(stations.url("/mp3"), guard=AddressGuard(resolve=loopback_resolver()))
    assert result == _failed(NightReason.PRIVATE_ADDRESS)
    assert stations.asked == [], "the name resolved to the loopback, so nothing was connected to"


async def test_a_name_is_refused_when_any_address_it_resolves_to_is_not_allowed() -> None:
    both = (LOOPBACK, ipaddress.IPv4Address("192.0.2.3"))
    guard = AddressGuard(resolve=loopback_resolver({"mixed.test": both}), allows=lambda a: a.is_loopback)
    with serve_stations() as stations:
        result = await _check(f"http://mixed.test:{stations.port}/mp3", guard=guard)
    assert result == _failed(NightReason.PRIVATE_ADDRESS)
    assert stations.asked == [], "the first address was allowed, but not every one"


async def test_a_name_that_does_not_resolve_is_refused() -> None:
    result = await _check("http://nowhere.test/live")
    assert result == _failed(NightReason.REFUSED)


async def test_a_name_that_resolves_to_no_address_is_refused() -> None:
    guard = AddressGuard(resolve=loopback_resolver({"empty.test": ()}), allows=lambda address: address.is_loopback)
    result = await _check("http://empty.test/live", guard=guard)
    assert result == _failed(NightReason.REFUSED)


async def test_the_system_resolver_answers_each_address_once_as_an_address() -> None:
    """A numeric host goes through getaddrinfo without a DNS query, so this needs no network."""
    assert await resolve_host("127.0.0.1", 80) == (LOOPBACK,)


@pytest.mark.parametrize("host", [BAD_HOST, LONG_LABEL_HOST])
async def test_the_system_resolver_cannot_encode_a_bad_dns_name(host: str) -> None:
    """getaddrinfo encodes a name before it asks anybody, so this needs no network; the test resolver does the same."""
    with pytest.raises(UnicodeError):
        await resolve_host(host, 80)
    with pytest.raises(UnicodeError):
        await loopback_resolver()(host, 80)


@pytest.mark.parametrize(
    "path",
    [pytest.param("/to-bad-host", id="a-redirect-hop"), pytest.param("/bad-host.pls", id="a-playlist-entry")],
)
async def test_a_hop_to_a_host_the_resolver_cannot_encode_fails_that_station_as_an_invalid_host(path: str) -> None:
    """A UnicodeError out of the resolver is that station's failure, never an exception out of the check."""
    with serve_stations() as stations:
        result = await _check(stations.url(path))
    assert result == _failed(NightReason.INVALID_HOST)


async def test_a_playlist_address_answering_a_web_page_fails_that_station_as_not_audio() -> None:
    """A page line holding ``http`` (a ``<meta http-equiv>``) is no stream, so it is never asked for."""
    with serve_stations() as stations:
        result = await _check(stations.url("/page.m3u"))
    assert result == _failed(NightReason.NOT_AUDIO)
    assert stations.asked == ["/page.m3u", "/page.m3u"], "the page names nothing, so the page itself is judged"


async def test_a_descriptor_whose_stream_url_is_no_address_fails_that_station_as_not_audio() -> None:
    """A ``streamUrl`` that is a web-page line is never asked for; the descriptor itself is judged."""
    with serve_stations() as stations:
        result = await _check(stations.url("/page.json"))
    assert result == _failed(NightReason.NOT_AUDIO)
    assert stations.asked == ["/page.json", "/page.json"], "the descriptor names nothing, so it is judged itself"


async def test_a_playlist_entry_on_a_port_out_of_range_is_passed_over_for_the_next_entry() -> None:
    with serve_stations() as stations:
        result = await _check(stations.url("/far-port.pls"))
    assert result == CheckResult(ok=True, codec=Codec.AAC, reason=NightReason.OK)
    assert stations.asked == ["/far-port.pls", "/aac"]


async def test_a_redirect_to_a_port_out_of_range_fails_that_station_as_refused() -> None:
    """httpx reads the port as a number; the connection refuses it rather than letting asyncio raise."""
    with serve_stations() as stations:
        result = await _check(stations.url("/to-far-port"))
    assert result == _failed(NightReason.REFUSED)
    assert stations.asked == ["/to-far-port"]


def _recording_guard(asked: list[tuple[str, int]]) -> AddressGuard:
    inner = loopback_resolver()

    async def resolve(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        asked.append((host, port))
        return await inner(host, port)

    return AddressGuard(resolve=resolve, allows=lambda address: address.is_loopback)


@pytest.mark.parametrize("port", [65536, OUT_OF_RANGE_PORT])
async def test_a_station_on_a_port_out_of_range_is_refused_before_its_host_is_resolved(port: int) -> None:
    """Port 0 is not among them: httpcore reads it as no port and connects to the scheme's own."""
    asked: list[tuple[str, int]] = []
    result = await _check(f"http://{STATIONS_NAME}:{port}/mp3", guard=_recording_guard(asked))
    assert result == _failed(NightReason.REFUSED)
    assert asked == [], "nothing was looked up for a port no connection can use"


@pytest.mark.parametrize("port", [1, 65535])
async def test_a_station_on_either_end_of_the_port_range_is_resolved_and_connected_to(port: int) -> None:
    """Nothing listens on these loopback ports, so the connect fails; the guard let it be tried."""
    asked: list[tuple[str, int]] = []
    result = await _check(f"http://{STATIONS_NAME}:{port}/mp3", guard=_recording_guard(asked))
    assert asked == [(STATIONS_NAME, port)]
    assert not result.ok


async def test_a_playlist_entry_whose_host_is_no_valid_a_label_is_passed_over_for_the_next_entry() -> None:
    """httpx raises idna's UnicodeError reading such a host; the entry is no address, as one it cannot parse."""
    with serve_stations() as stations:
        result = await _check(stations.url("/bad-a-label.pls"))
    assert result == CheckResult(ok=True, codec=Codec.AAC, reason=NightReason.OK)
    assert stations.asked == ["/bad-a-label.pls", "/aac"]


async def test_a_redirect_to_a_host_that_is_no_valid_a_label_fails_that_station_as_an_invalid_host() -> None:
    """httpx reads the ``Location`` itself while following it, so the UnicodeError comes from inside the request."""
    asked: list[tuple[str, int]] = []
    with serve_stations() as stations:
        result = await _check(stations.url("/to-bad-a-label"), guard=_recording_guard(asked))
    assert result == _failed(NightReason.INVALID_HOST)
    assert stations.asked == ["/to-bad-a-label"]
    assert asked == [(STATIONS_NAME, stations.port)], "the bad host was never looked up"


async def test_a_station_whose_own_host_is_no_valid_a_label_fails_as_an_invalid_host() -> None:
    """The screen drops such a station before a check; a check given one still answers for it alone."""
    result = await _check(f"http://{BAD_A_LABEL_HOST}/live")
    assert result == _failed(NightReason.INVALID_HOST)


async def test_a_playlist_entry_under_a_valid_a_label_is_followed() -> None:
    guard = AddressGuard(resolve=loopback_resolver({IDNA_HOST: (LOOPBACK,)}), allows=lambda a: a.is_loopback)
    with serve_stations() as stations:
        result = await _check(stations.url("/idna.pls"), guard=guard)
    assert result == CheckResult(ok=True, codec=Codec.AAC, reason=NightReason.OK)
    assert stations.asked == ["/idna.pls", "/aac"]


async def test_a_station_whose_own_host_the_resolver_cannot_encode_fails_as_an_invalid_host() -> None:
    result = await _check(f"http://{BAD_HOST}/live")
    assert result == _failed(NightReason.INVALID_HOST)


async def test_a_resolver_error_that_is_not_an_encoding_error_is_not_read_as_an_invalid_host() -> None:
    """Only the name's encoding failing makes a host one nobody can ask for; any other ValueError is a defect."""

    async def broken(_host: str, _port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        message = "a resolver defect, not a bad name"
        raise ValueError(message)

    guard = AddressGuard(resolve=broken, allows=lambda address: address.is_loopback)
    with pytest.raises(ValueError, match="a resolver defect, not a bad name") as raised:
        await _check(f"http://{STATIONS_NAME}/live", guard=guard)
    assert type(raised.value) is ValueError


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/to-m3u8", id="a-hop-is-an-m3u8"),
        pytest.param("/hls-type", id="an-hls-content-type"),
        pytest.param("/live.m3u", id="a-playlist-whose-body-is-hls"),
        pytest.param("/hls-as-audio", id="a-stream-whose-head-is-hls"),
    ],
)
async def test_hls_fails_as_hls_however_it_is_dressed(path: str) -> None:
    with serve_stations() as stations:
        result = await _check(stations.url(path))
    assert result == _failed(NightReason.HLS)
    assert "/aac" not in stations.asked, "an HLS segment is never fetched as if it were the stream"


async def test_a_refused_connection_fails_at_once() -> None:
    started = time.monotonic()
    result = await _check(refused_url(host=STATIONS_NAME))
    assert result == _failed(NightReason.REFUSED)
    assert time.monotonic() - started < 1.0


async def test_a_station_that_stalls_fails_at_the_deadline_not_later() -> None:
    with serve_stations() as stations:
        started = time.monotonic()
        result = await _check(stations.url("/stall"), timeout_s=0.5)
        elapsed = time.monotonic() - started
    assert result == _failed(NightReason.TIMEOUT)
    assert 0.5 <= elapsed < 1.5


def test_audio_is_found_past_the_first_scan_window() -> None:
    assert audio_codec(b"\x00" * 9000 + MP3[:4000]) is Codec.MP3
    assert audio_codec(b"<html>" * 3000) is None


async def test_no_more_checks_run_at_once_than_the_bound() -> None:
    live = 0
    most = 0
    with serve_stations() as stations:
        stations.delay_s = 0.1

        async with stream_client(concurrency=5, guard=LOOPBACK_ALLOWED) as client:

            async def counted(url: str) -> CheckResult:
                nonlocal live, most
                live += 1
                most = max(most, live)
                try:
                    return await check_stream(client, url, read_bytes=READ, timeout_s=5.0)
                finally:
                    live -= 1

            async def urls() -> AsyncIterator[str]:
                for _ in range(20):
                    yield stations.url("/slow-mp3")

            results = [result async for _, result in check_all(urls(), counted, concurrency=5)]
    assert most == 5
    assert [r.reason for r in results] == [NightReason.OK] * 20


async def test_a_bound_above_the_http_default_pool_runs_every_check_at_once() -> None:
    """httpx pools 100 connections by default: a night at 120 must not queue 20 checks inside their deadline."""
    bound = 120
    with serve_stations() as stations:
        stations.delay_s = 1.0
        async with stream_client(concurrency=bound, guard=LOOPBACK_ALLOWED) as client:

            async def check(url: str) -> CheckResult:
                return await check_stream(client, url, read_bytes=READ, timeout_s=10.0)

            async def urls() -> AsyncIterator[str]:
                for _ in range(bound):
                    yield stations.url("/slow-mp3")

            results = [result async for _, result in check_all(urls(), check, concurrency=bound)]
    assert stations.most_waiting == bound
    assert [r.reason for r in results] == [NightReason.OK] * bound


async def test_no_more_checks_run_against_one_host_than_its_bound() -> None:
    """Recorded by order, not by timing: each check yields to the loop while it holds its host."""
    gate = HostGate(per_host=2)
    live: dict[str, int] = {}
    most: dict[str, int] = {}

    async def recorded(url: str) -> CheckResult:
        async with gate.hold(url):
            host = url.split("/")[2]
            live[host] = live.get(host, 0) + 1
            most[host] = max(most.get(host, 0), live[host])
            for _ in range(3):
                await asyncio.sleep(0)
            live[host] -= 1
        return CheckResult(ok=True, codec=Codec.MP3, reason=NightReason.OK)

    async def urls() -> AsyncIterator[str]:
        for n in range(30):
            yield f"http://{'busy' if n % 3 else 'quiet'}.example:8000/{n}"

    results = [result async for _, result in check_all(urls(), recorded, concurrency=10)]
    assert len(results) == 30
    assert most == {"busy.example:8000": 2, "quiet.example:8000": 2}
    assert gate.hosts == 0, "a host's entry goes when its last check does"


async def test_a_host_is_one_host_however_its_address_is_spelled() -> None:
    gate = HostGate(per_host=1)
    order: list[str] = []
    release = asyncio.Event()

    async def first() -> None:
        async with gate.hold("http://Radio.Example:8000/a"):
            order.append("first in")
            await release.wait()
            order.append("first out")

    async def second() -> None:
        async with gate.hold("https://radio.example./b"):
            order.append("second in")

    running = asyncio.ensure_future(first())
    await asyncio.sleep(0)
    waiting = asyncio.ensure_future(second())
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    await asyncio.gather(running, waiting)
    assert order == ["first in", "first out", "second in"], "another case, port and a trailing dot: one host"
    assert gate.hosts == 0


async def test_waiting_for_a_host_is_not_counted_against_the_check_deadline() -> None:
    gate = HostGate(per_host=1)
    with serve_stations() as stations:
        stations.delay_s = 0.6
        async with stream_client(concurrency=2, guard=LOOPBACK_ALLOWED) as client:

            async def gated(url: str) -> CheckResult:
                async with gate.hold(url):
                    return await check_stream(client, url, read_bytes=READ, timeout_s=1.0)

            async def urls() -> AsyncIterator[str]:
                for _ in range(2):
                    yield stations.url("/slow-mp3")

            results = [result async for _, result in check_all(urls(), gated, concurrency=2)]
    assert stations.most_waiting == 1
    assert [r.reason for r in results] == [NightReason.OK, NightReason.OK], "the second waited 0.6 s, then had 1 s"


async def test_a_host_that_is_no_valid_a_label_still_gets_a_turn() -> None:
    """The gate is entered before the check; a host httpx cannot decode is counted under its URL."""
    gate = HostGate(per_host=1)
    async with gate.hold(f"http://{BAD_A_LABEL_HOST}/live"):
        assert gate.hosts == 1
    assert gate.hosts == 0


def test_a_host_bound_below_one_is_refused() -> None:
    with pytest.raises(ValueError, match="per_host must be at least 1, got 0"):
        HostGate(per_host=0)


async def test_the_next_item_is_taken_only_when_a_check_frees_a_slot() -> None:
    pulled = 0

    async def items() -> AsyncIterator[int]:
        nonlocal pulled
        for n in range(100):
            pulled += 1
            yield n

    async def quick(n: int) -> CheckResult:
        await asyncio.sleep(0.001 * (n % 3))
        return CheckResult(ok=True, codec=Codec.MP3, reason=NightReason.OK)

    checks = check_all(items(), quick, concurrency=4)
    first = await anext(checks)
    assert pulled == 4
    assert first[1].ok
    await checks.aclose()


async def test_a_consumer_that_stops_cancels_the_checks_still_running() -> None:
    cancelled: list[int] = []

    async def items() -> AsyncIterator[int]:
        for n in range(3):
            yield n

    async def slow_but_first(n: int) -> CheckResult:
        try:
            await asyncio.sleep(0 if n == 0 else 30)
        except asyncio.CancelledError:
            cancelled.append(n)
            raise
        return CheckResult(ok=True, codec=Codec.AAC, reason=NightReason.OK)

    checks = check_all(items(), slow_but_first, concurrency=3)
    item, _ = await anext(checks)
    await checks.aclose()
    assert item == 0
    assert sorted(cancelled) == [1, 2]


async def test_a_bound_below_one_is_refused() -> None:
    async def items() -> AsyncIterator[int]:
        yield 1

    async def never(_n: int) -> CheckResult:
        raise AssertionError

    with pytest.raises(ValueError, match="concurrency must be at least 1, got 0"):
        await anext(check_all(items(), never, concurrency=0))
