"""Reading radio-browser over real HTTP from loopback mirrors, and screening its rows.

The paging test counts the requests as well as the rows: a reader that stopped at the right row
but kept asking for pages would pass a row count and fail this one.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from fake_radio_browser import Mirror, row, serve_mirror

from soundtouch_zonemaster.domain.enums import Codec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_model import Candidate, NightReason
from stations_source import (
    USER_AGENT,
    Floors,
    Paging,
    RadioBrowser,
    RadioBrowserStation,
    SourceRow,
    SourceUnavailableError,
    discover_mirrors,
    radio_browser_client,
    screen,
)

FLOORS = Floors(country_floor=5, mp3_floor_kbps=64, aac_floor_kbps=32)
MALFORMED_ROW: dict[str, object] = {
    "stationuuid": "00000000-0000-4000-8000-0000000000ff",
    "name": "x",
    "url": "y",
    "votes": "many",
}


def _station(n: int, **changes: object) -> RadioBrowserStation:
    return RadioBrowserStation.model_validate(row(n, **changes))


async def _read(
    mirrors: list[Mirror], *, page_size: int = 5, attempts: int = 3, min_votes: int = 5, max_pages: int = 100
) -> tuple[list[SourceRow], RadioBrowser, list[float]]:
    """The rows of the pass that finished: each restart opens a new pass, and only the last one counts."""
    pauses: list[float] = []
    passes: list[list[SourceRow]] = [[]]

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    async with radio_browser_client() as client:
        paging = Paging(
            mirrors=tuple(m.base for m in mirrors),
            page_size=page_size,
            attempts=attempts,
            retry_pause_s=2.5,
            page_timeout_s=5.0,
            max_pages=max_pages,
        )
        source = RadioBrowser(client, paging, pause=pause)
        async for r in source.stations(min_votes=min_votes, on_restart=lambda: passes.append([])):
            passes[-1].append(r)
    return passes[-1], source, pauses


async def test_paging_stops_at_the_first_page_that_ends_below_the_floor() -> None:
    mirror = Mirror(rows=[row(n, votes=v) for n, v in enumerate([90, 80, 70, 60, 50, 40, 30, 20, 4, 3, 2, 1, 0])])
    with serve_mirror(mirror):
        rows, source, _ = await _read([mirror], page_size=4)
    assert mirror.offsets == [0, 4, 8]
    assert [r.votes for r in rows if isinstance(r, RadioBrowserStation)] == [90, 80, 70, 60, 50, 40, 30, 20, 4, 3, 2, 1]
    assert source.pages == 3


async def test_a_malformed_row_is_yielded_as_malformed_and_never_ends_the_paging() -> None:
    votes = [90, 80, 70, None, 60, 50, 40, 3, 2]
    rows_sent = [MALFORMED_ROW if v is None else row(n, votes=v) for n, v in enumerate(votes)]
    mirror = Mirror(rows=rows_sent, ordered=False)
    with serve_mirror(mirror):
        rows, _, _ = await _read([mirror], page_size=4)
    # Page 1 ends on the unreadable row, so its last READABLE row (70) decides: read on. Page 2
    # ends below the floor (3), so page 3 is never asked for.
    assert mirror.offsets == [0, 4]
    seen = [r if r is NightReason.MALFORMED else r.votes for r in rows]
    assert seen == [90, 80, 70, NightReason.MALFORMED, 60, 50, 40, 3]


async def test_a_full_page_with_no_readable_row_does_not_end_the_paging() -> None:
    mirror = Mirror(rows=[MALFORMED_ROW] * 4 + [row(n, votes=100) for n in range(2)], ordered=False)
    with serve_mirror(mirror):
        rows, _, _ = await _read([mirror], page_size=4)
    assert mirror.offsets == [0, 4]
    assert rows.count(NightReason.MALFORMED) == 4


async def test_a_row_that_is_not_an_object_is_malformed() -> None:
    mirror = Mirror(body=b'[["not", "a", "row"]]')
    with serve_mirror(mirror):
        rows, _, _ = await _read([mirror])
    assert rows == [NightReason.MALFORMED]


async def test_paging_stops_at_a_short_page() -> None:
    mirror = Mirror(rows=[row(n, votes=100) for n in range(6)])
    with serve_mirror(mirror):
        rows, _, _ = await _read([mirror], page_size=4)
    assert (mirror.offsets, len(rows)) == ([0, 4], 6)


async def test_every_request_speaks_its_agent_string() -> None:
    mirror = Mirror(rows=[row(1)])
    with serve_mirror(mirror):
        await _read([mirror])
    assert mirror.agents == [USER_AGENT]
    assert USER_AGENT.startswith("soundtouch-zonemaster-stations/")


async def test_a_failing_mirror_hands_the_page_to_the_next_after_a_pause() -> None:
    first, second = Mirror(rows=[row(1)], fail_next=1), Mirror(rows=[row(1), row(2)])
    with serve_mirror(first), serve_mirror(second):
        rows, source, pauses = await _read([first, second])
    assert (first.offsets, second.offsets) == ([0], [0])
    assert (len(rows), source.retries, pauses) == (2, 1, [2.5])


async def test_a_mirror_failing_mid_pass_restarts_the_whole_pass_on_the_next_mirror() -> None:
    """Two mirrors can order equal votes differently, so a pass is never stitched from two of them.

    ``_read`` keeps only what the pass that finished yielded: the first mirror's page stays in the
    rows only if the restart was never announced.
    """
    first = Mirror(rows=[row(n, votes=100) for n in range(1, 9)], fail_offset=4)
    second = Mirror(rows=[row(n, votes=100) for n in range(11, 17)])
    with serve_mirror(first), serve_mirror(second):
        rows, source, pauses = await _read([first, second], page_size=4)
    assert (first.offsets, second.offsets) == ([0, 4], [0, 4]), "the second mirror is read from its first page"
    assert [r.stationuuid for r in rows if isinstance(r, RadioBrowserStation)] == [
        row(n)["stationuuid"] for n in range(11, 17)
    ]
    assert (source.pages, source.retries, pauses) == (3, 1, [2.5])


async def test_a_mirror_that_ignores_the_offset_ends_its_pass_and_the_next_mirror_reads_one() -> None:
    """A mirror (or a cache in front of one) answering every offset with the first page: its second full
    page adds no station the pass has not read, so the pass is broken there, not read for ever."""
    first_page = [row(n, votes=100) for n in range(1, 5)]
    ignoring = Mirror(body=json.dumps(first_page).encode())
    whole = Mirror(rows=[row(n, votes=100) for n in range(11, 14)])
    with serve_mirror(ignoring), serve_mirror(whole):
        async with asyncio.timeout(30):  # a pass that never ends fails here instead of hanging the suite
            rows, source, pauses = await _read([ignoring, whole], page_size=4)
    assert (ignoring.offsets, whole.offsets) == ([0, 4], [0])
    assert [r.stationuuid for r in rows if isinstance(r, RadioBrowserStation)] == [
        row(n)["stationuuid"] for n in range(11, 14)
    ]
    assert (source.pages, source.retries, pauses) == (3, 1, [2.5])


async def test_a_full_page_holding_one_station_the_pass_has_not_read_goes_on() -> None:
    """Radio-browser's vote order shifts while it is paged, so a page may repeat rows; one new row is enough."""
    pages = [row(n, votes=100) for n in (1, 2, 3, 4, 1, 2, 3, 5)] + [row(6, votes=100)]
    mirror = Mirror(rows=pages, ordered=False)
    with serve_mirror(mirror):
        rows, source, _ = await _read([mirror], page_size=4, attempts=1)
    assert (mirror.offsets, len(rows), source.retries) == ([0, 4, 8], 9, 0)


async def test_a_pass_longer_than_its_page_cap_is_broken_and_the_night_stops() -> None:
    mirror = Mirror(rows=[row(n, votes=100) for n in range(1, 13)])
    with serve_mirror(mirror), pytest.raises(SourceUnavailableError, match="more than 2 pages"):
        async with asyncio.timeout(30):
            await _read([mirror], page_size=4, attempts=1, max_pages=2)
    assert mirror.offsets == [0, 4]


async def test_a_pass_that_ends_on_its_last_allowed_page_is_whole() -> None:
    mirror = Mirror(rows=[row(n, votes=100) for n in range(1, 8)])
    with serve_mirror(mirror):
        rows, source, _ = await _read([mirror], page_size=4, attempts=1, max_pages=2)
    assert (mirror.offsets, len(rows), source.retries) == ([0, 4], 7, 0)


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (b"<html>maintenance</html>", "not JSON"),
        (b'{"error": "x"}', "not a list but dict"),
        (b"[" + b" " * 50_000 + b"]", "page larger than 40960 bytes"),
    ],
)
async def test_a_page_that_is_not_a_station_list_is_a_failed_attempt(body: bytes, said: str) -> None:
    mirror = Mirror(body=body)
    with serve_mirror(mirror), pytest.raises(SourceUnavailableError) as stopped:
        await _read([mirror], attempts=2)
    assert said in str(stopped.value)
    assert mirror.offsets == [0, 0]


@pytest.mark.parametrize(
    ("status", "retry_after", "paused"),
    [
        pytest.param(429, "4", 4.0, id="429-seconds"),
        pytest.param(503, "4", 4.0, id="503-seconds"),
        pytest.param(429, "1", 2.5, id="never-shorter-than-retry-pause"),
        pytest.param(503, "86400", 5.0, id="capped-at-page-timeout"),
        pytest.param(429, "Fri, 31 Dec 2100 23:59:59 GMT", 5.0, id="a-date-capped-at-page-timeout"),
        pytest.param(503, "Sat, 01 Jan 2000 00:00:00 GMT", 2.5, id="a-date-gone-by"),
        pytest.param(429, "soon", 2.5, id="unreadable"),
        pytest.param(429, "-4", 2.5, id="negative"),
        pytest.param(429, "4.5", 2.5, id="not-whole-seconds"),
        pytest.param(502, "4", 2.5, id="only-429-and-503"),
    ],
)
async def test_a_busy_mirror_s_retry_after_is_honoured_within_bounds(
    status: int, retry_after: str, paused: float
) -> None:
    mirror = Mirror(rows=[row(1)], fail_next=1, fail_status=status, retry_after=retry_after)
    with serve_mirror(mirror):
        rows, source, pauses = await _read([mirror])
    assert (len(rows), source.retries, pauses) == (1, 1, [paused])


async def test_the_night_stops_when_every_attempt_fails() -> None:
    mirror = Mirror(fail_next=10, fail_status=503)
    with serve_mirror(mirror), pytest.raises(SourceUnavailableError, match=r"in 3 attempts: .*HTTP 503"):
        await _read([mirror], attempts=3)
    assert mirror.offsets == [0, 0, 0]


def test_a_row_becomes_a_candidate_with_its_fields_cleaned() -> None:
    station = _station(7, name="  Jazz Radio ", countrycode="at", codec="AAC+", bitrate=48, tags="Jazz, Smooth Jazz")
    assert screen(station, FLOORS) == Candidate(
        id="00000000-0000-4000-8000-000000000007",
        name="Jazz Radio",
        url="http://stream.example.org/7",
        claimed_codec=Codec.AAC,
        bitrate=48,
        country="AT",
        tags=("jazz", "smooth jazz"),
        votes=993,
        homepage="https://example.org/7",
        favicon="",
    )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"hls": 1}, NightReason.HLS),
        ({"codec": "OGG"}, NightReason.CODEC),
        ({"votes": 4}, NightReason.VOTES),
        ({"votes": 2**31}, NightReason.MALFORMED),
        ({"bitrate": 63}, NightReason.BITRATE),
        ({"codec": "AAC", "bitrate": 31}, NightReason.BITRATE),
        ({"bitrate": 0}, NightReason.BITRATE),
        ({"countrycode": ""}, NightReason.COUNTRY),
        ({"stationuuid": "not-a-uuid"}, NightReason.MALFORMED),
        ({"name": "   "}, NightReason.MALFORMED),
        ({"url": "javascript:alert(1)"}, NightReason.MALFORMED),
        ({"url": "stream.example.org/1"}, NightReason.MALFORMED),
        ({"url": "http://203.0.113.20:8000/live"}, NightReason.PRIVATE_ADDRESS),
        ({"url": "http://localhost/live"}, NightReason.PRIVATE_ADDRESS),
        ({"url": "http://[::1]/live", "hls": 1}, NightReason.HLS),
        ({"url": "http://a..b.example.com/live"}, NightReason.INVALID_HOST),
        ({"url": "http://" + "x" * 64 + ".example.com/s"}, NightReason.INVALID_HOST),
        ({"url": "http://stream.example.org:65536/live"}, NightReason.MALFORMED),
        ({"url": "http://stream.example.org:99999/live"}, NightReason.MALFORMED),
        ({"url": "http://xn--zz.example/live"}, NightReason.INVALID_HOST),
    ],
)
def test_a_row_the_house_cannot_use_is_dropped_with_its_reason(changes: dict[str, object], reason: NightReason) -> None:
    assert screen(_station(1, **changes), FLOORS) is reason


def test_a_station_under_a_valid_a_label_passes_the_screen() -> None:
    candidate = screen(_station(1, url="http://xn--bcher-kva.example/live"), FLOORS)
    assert isinstance(candidate, Candidate)


@pytest.mark.parametrize("port", [1, 65535])
def test_a_station_on_either_end_of_the_port_range_passes_the_screen(port: int) -> None:
    candidate = screen(_station(1, url=f"http://stream.example.org:{port}/live"), FLOORS)
    assert isinstance(candidate, Candidate)


@pytest.mark.parametrize(
    "value", ["www.example.org", "javascript:alert(1)", "data:image/png;base64,AAAA", "ftp://x.org"]
)
def test_a_homepage_or_favicon_the_library_cannot_hold_is_left_empty_not_a_reason_to_drop(value: str) -> None:
    candidate = screen(_station(1, homepage=value, favicon=value), FLOORS)
    assert isinstance(candidate, Candidate)
    assert (candidate.homepage, candidate.favicon) == ("", "")


def _full_width_digits(text: str) -> str:
    """``text`` with each ASCII digit as its full-width form, which NFKC (and a browser) reads back as the digit."""
    return "".join(chr(0xFF10 + int(c)) if c.isdigit() else c for c in text)


@pytest.mark.parametrize(
    "value",
    [
        "http://192.0.2.10/logo.png",  # a literal address that is not global (Python counts it private)
        "http://127.0.0.1/logo.png",
        "http://169.254.7.7/logo.png",
        "http://0.0.0.0/logo.png",
        "http://[::1]/logo.png",
        "http://[fe80::1]/logo.png",
        "http://[2001:db8::7]/logo.png",
        "http://[::ffff:127.0.0.1]/logo.png",
        "http://[::ffff:192.0.2.10]/logo.png",
        "http://2130706433/logo.png",  # 127.0.0.1 spelled as one number, which a browser reads as the address
        "http://" + _full_width_digits("127.0.0.1") + "/logo.png",
        "http://localhost:8080/logo.png",
        "http://app.localhost/logo.png",
        "http://printer.local/logo.png",
        "http://NAS.Local./logo.png",
        "http://radio.lan/logo.png",
        "http://box.home.arpa/logo.png",
        "http://service.internal/logo.png",
    ],
)
def test_a_homepage_or_favicon_on_a_home_network_host_is_left_empty_and_the_station_kept(value: str) -> None:
    candidate = screen(_station(1, homepage=value, favicon=value), FLOORS)
    assert isinstance(candidate, Candidate)
    assert (candidate.homepage, candidate.favicon) == ("", "")


@pytest.mark.parametrize(
    "value",
    [
        "https://example.org/logo.png",
        "http://1.1.1.1/logo.png",
        "http://[2606:4700:4700::1111]/logo.png",
        "https://localhost.example.org/logo.png",
        "https://lan.example.com/logo.png",
        "https://shop.local.example.com/logo.png",
        "https://xn--bcher-kva.example/logo.png",
        "https://b" + chr(0xFC) + "cher.example/logo.png",
    ],
)
def test_a_homepage_or_favicon_on_a_public_host_is_kept(value: str) -> None:
    candidate = screen(_station(1, homepage=value, favicon=value), FLOORS)
    assert isinstance(candidate, Candidate)
    assert (candidate.homepage, candidate.favicon) == (value, value)


async def test_discovery_keeps_the_radio_browser_servers_dns_names_once_each_shuffled() -> None:
    names = {
        "192.0.2.1": "de1.api.radio-browser.info",
        "192.0.2.2": "fi1.api.radio-browser.info.",
        "2001:db8::1": "de1.api.radio-browser.info",
        "192.0.2.3": "mirror.example.org",
        "192.0.2.4": "api.radio-browser.info.example.org",
    }
    asked: list[str] = []

    async def lookup(name: str) -> tuple[str, ...]:
        asked.append(name)
        return (*names, "192.0.2.9")

    async def reverse(address: str) -> str:
        if address not in names:
            raise OSError("no name")
        return names[address]

    found = await discover_mirrors(lookup=lookup, reverse=reverse, shuffle=lambda servers: servers.reverse())
    assert asked == ["all.api.radio-browser.info"]
    assert found == ("https://fi1.api.radio-browser.info", "https://de1.api.radio-browser.info")


async def test_discovery_that_cannot_look_up_finds_nothing() -> None:
    async def lookup(_name: str) -> tuple[str, ...]:
        raise OSError("no resolver")

    async def reverse(_address: str) -> str:
        raise AssertionError

    assert await discover_mirrors(lookup=lookup, reverse=reverse) == ()


async def test_discovery_with_the_system_resolver_runs_without_the_network() -> None:
    """localhost resolves from the hosts file, and its reverse name is no radio-browser server."""
    assert await discover_mirrors(name="localhost") == ()
