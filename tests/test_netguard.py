"""The guard a library station is fetched through: where it may connect, and where it may not.

Every station here is on the loopback (``fake_stations``), named ``STATIONS_NAME`` and reached
through ``loopback_resolver``. The production policy refuses the loopback, so a test that must get
through passes a policy that allows it; one that must be refused keeps the production policy or
names the loopback LITERALLY, which the request rule refuses whatever the policy says.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import threading
import time
from typing import TYPE_CHECKING

import httpx
import pytest
from fake_stations import LOOPBACK, MP3, OUT_OF_RANGE_PORT, loopback_resolver, serve_stations

from soundtouch_zonemaster.adapters.netguard import (
    AddressGuard,
    GuardRefusal,
    GuardRefusedError,
    guarded_client,
    resolve_host,
)
from soundtouch_zonemaster.adapters.soundtouch.source import RingBuffer, StreamSource
from soundtouch_zonemaster.adapters.soundtouch.zone_master import ZoneMaster
from soundtouch_zonemaster.domain.station import Station, StationRequest

if TYPE_CHECKING:
    import httpx


def _loopback_allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address == LOOPBACK


ON_THE_LOOPBACK = AddressGuard(resolve=loopback_resolver(), allows=_loopback_allowed)
"""The test's stations reachable by name; the request rule still refuses the literal loopback."""

PUBLIC_ONLY = AddressGuard(resolve=loopback_resolver())
"""The production policy, with the test's name resolving to the loopback it refuses."""


async def _get(guard: AddressGuard, url: str) -> httpx.Response:
    async with guarded_client(headers={}, guard=guard) as client, client.stream("GET", url) as response:
        return response


async def test_a_station_the_guard_allows_plays_through_it() -> None:
    with serve_stations() as stations:
        response = await _get(ON_THE_LOOPBACK, stations.url("/moved"))
    assert response.status_code == 200
    assert stations.asked == ["/moved", "/mp3"]


async def test_a_name_that_resolves_to_a_private_address_is_refused_before_anything_is_sent() -> None:
    with serve_stations() as stations, pytest.raises(GuardRefusedError) as refused:
        await _get(PUBLIC_ONLY, stations.url("/mp3"))
    assert refused.value.refusal is GuardRefusal.PRIVATE_ADDRESS
    assert "127.0.0.1" in str(refused.value)
    assert stations.asked == []


async def test_a_literal_private_address_is_refused_whatever_the_policy_allows() -> None:
    with serve_stations() as stations, pytest.raises(GuardRefusedError) as refused:
        await _get(ON_THE_LOOPBACK, f"http://127.0.0.1:{stations.port}/mp3")
    assert refused.value.refusal is GuardRefusal.PRIVATE_ADDRESS
    assert stations.asked == []


async def test_the_guard_judges_a_request_before_the_caller_s_own_hooks_see_it() -> None:
    """A caller's request hook (the curator's HLS check) never decides for a host the guard refuses."""
    seen: list[str] = []

    async def caller_hook(request: httpx.Request) -> None:
        seen.append(str(request.url))

    async with guarded_client(headers={}, guard=ON_THE_LOOPBACK, event_hooks={"request": [caller_hook]}) as client:
        with pytest.raises(GuardRefusedError) as refused:
            await client.get("http://127.0.0.1:9/live.m3u8")
    assert refused.value.refusal is GuardRefusal.PRIVATE_ADDRESS
    assert seen == []


async def test_a_redirect_to_a_private_address_is_refused_before_it_is_followed() -> None:
    with serve_stations() as stations, pytest.raises(GuardRefusedError) as refused:
        await _get(ON_THE_LOOPBACK, stations.url("/to-loopback"))
    assert refused.value.refusal is GuardRefusal.PRIVATE_ADDRESS
    assert stations.asked == ["/to-loopback"]


async def test_a_port_no_socket_can_reach_is_refused_by_name() -> None:
    with serve_stations() as stations, pytest.raises(GuardRefusedError) as refused:
        await _get(ON_THE_LOOPBACK, stations.url("/to-far-port"))
    assert refused.value.refusal is GuardRefusal.BAD_PORT
    assert str(OUT_OF_RANGE_PORT) in str(refused.value)


async def test_a_name_no_resolver_can_ask_for_is_refused_by_name() -> None:
    with serve_stations() as stations, pytest.raises(GuardRefusedError) as refused:
        await _get(ON_THE_LOOPBACK, stations.url("/to-bad-host"))
    assert refused.value.refusal is GuardRefusal.INVALID_HOST


def test_a_station_carries_public_only_into_the_request_that_starts_it_again() -> None:
    station = Station(1, "http://stream.example.org/live", "Library", "<ContentItem/>", public_only=True)
    assert station.as_request().public_only is True
    assert Station(1, "http://x/live", "House", "<ContentItem/>").as_request().public_only is False


async def _source_fetching(url: str, *, public_only: bool, guard: AddressGuard) -> tuple[StreamSource, list[str]]:
    lines: list[str] = []
    station = Station(1, url, "Test", "<ContentItem/>", public_only=public_only)
    source = StreamSource(station, RingBuffer(), lambda kind, text: lines.append(f"{kind} {text}"), guard=guard)
    source.start(lambda: 0)
    return source, lines


async def test_a_library_station_is_fetched_through_the_guard_and_given_up_once_it_refuses() -> None:
    with serve_stations() as stations:
        source, lines = await _source_fetching(stations.url("/to-loopback"), public_only=True, guard=ON_THE_LOOPBACK)
        started = time.monotonic()
        with pytest.raises(LookupError):
            await source.ring.wait_for(0, 1, timeout=5.0)
        elapsed = time.monotonic() - started
        await asyncio.sleep(1.5)
        await source.stop()
    assert elapsed < 2.0
    assert stations.asked == ["/to-loopback"]
    refusals = [line for line in lines if "refused by the guard" in line]
    assert len(refusals) == 1
    assert "private_address" in refusals[0]


async def test_a_house_channel_is_not_fetched_through_the_guard() -> None:
    with serve_stations() as stations:
        source, _lines = await _source_fetching(
            f"http://127.0.0.1:{stations.port}/mp3", public_only=False, guard=PUBLIC_ONLY
        )
        await source.ring.wait_for(0, 4096, timeout=5.0)
        await source.stop()
    assert source.ring.read(0, 4) == MP3[:4]


async def test_the_master_refuses_an_encoded_answer_rather_than_decoding_it() -> None:
    """A house channel too: a body sent compressed is never inflated into the ring."""
    with serve_stations() as stations:
        source, lines = await _source_fetching(
            f"http://127.0.0.1:{stations.port}/gzip-mp3", public_only=False, guard=PUBLIC_ONLY
        )
        try:
            deadline = time.monotonic() + 5.0
            while not any("Content-Encoding 'gzip'" in line for line in lines):
                assert time.monotonic() < deadline, "the fetch never refused the encoded answer"
                await asyncio.sleep(0.02)
        finally:
            await source.stop()
    assert source.ring.end_offset == 0, "nothing was decoded into the ring"
    assert set(stations.accept_encodings) == {"identity"}


async def test_the_master_hands_public_only_to_the_station_it_fetches() -> None:
    master = ZoneMaster(bind_ip="127.0.0.1", device_id="AABBCC0000A1", log=lambda _k, _t: None, guard=ON_THE_LOOPBACK)
    with serve_stations() as stations:
        request = StationRequest(stations.url("/mp3"), "Library", "<ContentItem/>", public_only=True)
        station = await master.play(request, first_bytes_timeout_s=5.0)
        try:
            assert station is not None
            assert station.public_only is True
            assert master.sources[station.url_id].station.public_only is True
            assert master.sources[station.url_id].t0_us is not None
        finally:
            await master.stop_station()
    # The master peeks at a station before it streams it, so the one address is asked twice.
    assert set(stations.asked) == {"/mp3"}


# The system resolver blocks a thread, and nothing on the loop can take that thread back. A stop
# that cancels a lookup must not then wait for it: the service runs under asyncio.run, whose exit
# joins every thread of the loop's default executor, and glibc's timeouts against a resolver that
# stopped answering run to many seconds per server. ``socket.getaddrinfo`` is the network's edge,
# so it is the one thing these replace.


def _hung_lookup(released: threading.Event) -> object:
    def lookup(*_args: object, **_kwargs: object) -> object:
        released.wait(10.0)
        raise socket.gaierror(socket.EAI_AGAIN, "the resolver did not answer")

    return lookup


def test_a_stop_during_a_hung_name_lookup_does_not_wait_for_the_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    released = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", _hung_lookup(released))

    async def stopped_during_the_lookup() -> None:
        lookup = asyncio.create_task(resolve_host("radio.example.net", 80))
        await asyncio.sleep(0.1)
        lookup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await lookup

    started = time.monotonic()
    try:
        asyncio.run(stopped_during_the_lookup())
    finally:
        released.set()
    assert time.monotonic() - started < 2.0


def test_the_resolver_answers_what_the_system_resolver_says_and_raises_what_it_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.7", 80)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::7", 80, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.7", 80)),
    ]

    def answering(*_args: object, **_kwargs: object) -> object:
        return answers

    monkeypatch.setattr(socket, "getaddrinfo", answering)
    found = asyncio.run(resolve_host("radio.example.net", 80))
    assert found == (ipaddress.ip_address("198.51.100.7"), ipaddress.ip_address("2001:db8::7"))

    def refusing(*_args: object, **_kwargs: object) -> object:
        raise UnicodeError("label empty or too long")

    monkeypatch.setattr(socket, "getaddrinfo", refusing)
    with pytest.raises(UnicodeError, match="label empty"):
        asyncio.run(resolve_host("a..b.example.com", 80))
