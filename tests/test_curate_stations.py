"""Whole nights of the curator, against a loopback radio-browser and loopback stations.

Nothing here reaches the network: the mirror is ``fake_radio_browser`` and every station URL points
at ``fake_stations``, which serves real MP3 and AAC frames, an HTML page, and a closed port. The
CLI tests set the mirror through the environment layer, the way a host would, so they run the
command exactly as a timer would.
"""

import asyncio
import fcntl
import json
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass, fields
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fake_radio_browser import Mirror, row, serve_mirror
from fake_stations import (
    BAD_HOST,
    LONG_LABEL_HOST,
    STATIONS_NAME,
    Stations,
    loopback_resolver,
    refused_url,
    serve_stations,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from curate_stations import (
    SEED_README,
    SEED_STYLES,
    NightNetwork,
    NightOptions,
    NightReport,
    SourceTooSmallError,
    main,
    run_night,
)
from stations_check import AddressGuard
from stations_model import NightReason
from stations_settings import ENV_PREFIX, CurateSettings
from stations_source import SourceUnavailableError
from stations_spool import MergeCounts

if TYPE_CHECKING:
    import ipaddress
    from collections.abc import Awaitable, Callable, Iterator

NIGHT = date(2026, 12, 1)


async def _no_pause(_seconds: float) -> None:
    """Retries on loopback need no pause."""


async def _no_servers() -> tuple[str, ...]:
    """DNS lists no radio-browser server, so a night reads the configured mirror (the loopback one)."""
    return ()


TODAY = date(2026, 12, 31)
"""The test's own clock: every night a test runs lies on or before it, whatever the real date is."""

NETWORK = NightNetwork(
    guard=AddressGuard(resolve=loopback_resolver(), allows=lambda address: address.is_loopback),
    pause=_no_pause,
    discover=_no_servers,
    today=lambda: TODAY,
)
"""The stations are reached by name through the test's resolver, the loopback allowed; production
refuses it (``tests/test_stations_check.py::test_the_default_policy_refuses_the_loopback``). DNS
discovery is replaced, so no test asks the real DNS for radio-browser's servers, and the clock is
``TODAY``."""


def _settings(tmp_path: Path, mirror: Mirror, **changes: object) -> CurateSettings:
    values: dict[str, object] = {
        "data_dir": str(tmp_path / "data"),
        "state_dir": str(tmp_path / "state"),
        "mirrors": (mirror.base,),
        "page_size": 4,
        "attempts": 2,
        "concurrency": 4,
        "timeout_s": 2.0,
    }
    values.update(changes)
    (tmp_path / "data").mkdir(exist_ok=True)
    return CurateSettings.model_validate(values)


def _night(settings: CurateSettings, night: date = NIGHT, *, dry_run: bool = False) -> NightReport:
    return asyncio.run(run_night(settings, NightOptions(night=night, dry_run=dry_run), network=NETWORK))


def _lines(tmp_path: Path) -> dict[str, list[dict[str, object]]]:
    folder = tmp_path / "data" / "stations"
    return {
        path.name: [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for path in sorted(folder.glob("*.jsonl"))
    }


def _history_rows(tmp_path: Path) -> int:
    with closing(sqlite3.connect(tmp_path / "state" / "history.sqlite")) as db:
        return int(db.execute("SELECT count(*) FROM night").fetchone()[0])


def _playing(stations: Stations, count: int, *, start: int = 1) -> list[dict[str, object]]:
    return [row(n, url=stations.url("/mp3"), votes=900 - n) for n in range(start, start + count)]


@pytest.fixture(autouse=True)
def _a_state_dir_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's nights keep their lock and history under its own ``tmp_path``.

    A run that names no ``--state-dir`` would otherwise take the configured default, the
    developer's real state directory: its history is written there, and two such tests on two
    xdist workers meet on its one lock, so one is refused ``AlreadyRunning`` before it reaches
    the refusal it tests. ``--state-dir`` on the command line still wins over this.
    """
    monkeypatch.setenv(f"{ENV_PREFIX}CURATE__STATE_DIR", str(tmp_path / "default-state"))


@pytest.fixture
def stations() -> Iterator[Stations]:
    """The loopback stations under a DNS name: the check refuses a literal loopback stream address."""
    with serve_stations(host=STATIONS_NAME) as served:
        yield served


def test_a_first_night_writes_the_library_and_says_why_each_station_is_missing(
    tmp_path: Path, stations: Stations
) -> None:
    mirror = Mirror(
        rows=[
            row(1, url=stations.url("/mp3"), name="Jazz One", tags="jazz", votes=500),
            row(2, url=stations.url("/aac"), codec="AAC+", bitrate=48, tags="rock,hiphop", votes=400),
            row(3, url=stations.url("/html"), votes=300),
            row(4, url=refused_url(host=STATIONS_NAME), votes=200),
            row(5, url=stations.url("/mp3"), codec="AAC", bitrate=48, votes=150),
            row(10, url=stations.url("/mp3"), codec="AAC", bitrate=128, votes=140),
            row(6, url=stations.url("/mp3"), hls=1, votes=120),
            row(7, url=stations.url("/mp3"), codec="OGG", votes=110),
            row(11, url=stations.url("/mp3"), name=None, votes=105),
            row(12, url="http://203.0.113.20:8000/live", votes=100),
            row(8, url=stations.url("/mp3"), countrycode="DE", tags="chillout", votes=20),
            row(9, url=stations.url("/mp3"), votes=4),
        ]
    )
    with serve_mirror(mirror):
        report = _night(_settings(tmp_path, mirror))
    assert (report.written, report.stopped, report.styles_seeded) == (True, False, True)
    assert report.filtered == {"hls": 1, "codec": 1, "malformed": 1, "private_address": 1, "votes": 1}
    assert report.check_failures == {"not_audio": 1, "refused": 1, "bitrate": 1}
    assert {type(reason) for reason in [*report.filtered, *report.check_failures]} == {NightReason}
    assert (report.checked, report.passed, report.active, report.unmatched) == (7, 4, 4, 0)
    assert report.countries == {"AT": 3, "DE": 1}
    assert (report.shelves["21"].stations, report.shelves["12"].stations, report.shelves["56"].stations) == (2, 1, 1)
    assert (report.shelves["41"].stations, report.shelves["41"].world) == (1, 0)
    files = _lines(tmp_path)
    assert list(files) == ["at.jsonl", "de.jsonl"]
    # Station 10 claims AAC and streams MP3: the line carries what the check heard.
    assert [r["codec"] for r in files["at.jsonl"]] == ["mp3", "aac", "mp3"]
    assert (tmp_path / "data" / "styles.json").read_bytes() == SEED_STYLES.read_bytes()
    assert _history_rows(tmp_path) == 7
    assert not (tmp_path / "state" / "night.sqlite").exists()


def test_no_more_stations_of_one_host_are_checked_at_once_than_per_host(tmp_path: Path, stations: Stations) -> None:
    stations.delay_s = 0.2
    mirror = Mirror(rows=[row(n, url=stations.url("/slow-mp3"), votes=900 - n) for n in range(1, 7)])
    with serve_mirror(mirror):
        report = _night(_settings(tmp_path, mirror, concurrency=4, per_host=1))
    assert (report.checked, report.passed) == (6, 6)
    assert stations.most_waiting == 1, "every station is on one host, so one check at a time"


def test_the_envelope_carries_the_night_s_wall_time(tmp_path: Path, stations: Stations) -> None:
    """Three checks of 0.2 s one after another: a night that took them cannot report less than 0.6 s."""
    stations.delay_s = 0.2
    mirror = Mirror(rows=[row(n, url=stations.url("/slow-mp3"), votes=900 - n) for n in range(1, 4)])
    with serve_mirror(mirror):
        started = time.monotonic()
        report = _night(_settings(tmp_path, mirror, concurrency=1), dry_run=True)
        took = time.monotonic() - started
    assert 0.6 <= report.elapsed_s <= took


def test_the_servers_dns_lists_are_read_before_the_configured_mirrors(tmp_path: Path, stations: Stations) -> None:
    listed, configured = Mirror(rows=_playing(stations, 2)), Mirror(rows=_playing(stations, 3))
    with serve_mirror(listed), serve_mirror(configured):

        async def discovered() -> tuple[str, ...]:
            return (listed.base,)

        network = NightNetwork(guard=NETWORK.guard, pause=_no_pause, discover=discovered, today=NETWORK.today)
        options = NightOptions(night=NIGHT, dry_run=True)
        report = asyncio.run(run_night(_settings(tmp_path, configured), options, network=network))
    assert (report.checked, configured.offsets) == (2, [])


async def _too_slow() -> tuple[str, ...]:
    await asyncio.sleep(10)
    return (refused_url(host="127.0.0.1").removesuffix("/mp3"),)


async def _resolver_error() -> tuple[str, ...]:
    raise OSError("no resolver")


@pytest.mark.parametrize("discover", [_too_slow, _resolver_error], ids=["too-slow", "resolver-error"])
def test_a_discovery_that_fails_falls_back_to_the_configured_mirrors(
    tmp_path: Path, stations: Stations, discover: Callable[[], Awaitable[tuple[str, ...]]]
) -> None:
    configured = Mirror(rows=_playing(stations, 3))
    with serve_mirror(configured):
        network = NightNetwork(guard=NETWORK.guard, pause=_no_pause, discover=discover, today=NETWORK.today)
        settings = _settings(tmp_path, configured, page_timeout_s=0.3)
        started = time.monotonic()
        report = asyncio.run(run_night(settings, NightOptions(night=NIGHT, dry_run=True), network=network))
    assert (report.checked, configured.offsets) == (3, [0])
    assert time.monotonic() - started < 5, "a slow discovery is given one page's time, not its own"


def test_a_mirror_failing_mid_pass_leaves_nothing_of_its_pass_behind(tmp_path: Path, stations: Stations) -> None:
    """The broken pass's first page was already spooled: the restart throws it away with its counts."""
    broken = Mirror(rows=_playing(stations, 6), fail_offset=4)
    whole = Mirror(rows=_playing(stations, 3, start=20))
    with serve_mirror(broken), serve_mirror(whole):
        report = _night(_settings(tmp_path, broken, mirrors=(broken.base, whole.base)))
    assert (report.source_rows, report.checked, report.source_retries) == (3, 3, 1)
    assert [r["id"] for r in _lines(tmp_path)["at.jsonl"]] == [row(n)["stationuuid"] for n in range(20, 23)]


def test_a_mirror_that_ignores_the_offset_ends_its_pass_and_the_night_reads_the_next_mirror(
    tmp_path: Path, stations: Stations
) -> None:
    """The first mirror answers every offset with the same full page; the night still ends, from the second."""
    ignoring = Mirror(body=json.dumps(_playing(stations, 4)).encode())
    whole = Mirror(rows=_playing(stations, 3, start=20))
    with serve_mirror(ignoring), serve_mirror(whole):
        settings = _settings(tmp_path, ignoring, mirrors=(ignoring.base, whole.base))
        # A night that pages for ever fails here instead of hanging the suite.
        report = asyncio.run(asyncio.wait_for(run_night(settings, NightOptions(night=NIGHT), network=NETWORK), 20))
    assert (ignoring.offsets, report.source_retries, report.source_rows, report.checked) == ([0, 4], 1, 3, 3)
    assert [r["id"] for r in _lines(tmp_path)["at.jsonl"]] == [row(n)["stationuuid"] for n in range(20, 23)]


def test_the_page_cap_setting_reaches_the_source(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 9))
    with serve_mirror(mirror), pytest.raises(SourceUnavailableError, match="more than 2 pages"):
        _night(_settings(tmp_path, mirror, max_pages=2))
    assert mirror.offsets == [0, 4, 0, 4]


def test_a_retired_duplicate_stays_retired_on_a_night_the_copy_that_beat_it_fails(
    tmp_path: Path, stations: Stations
) -> None:
    """Night one adds the 64 kbit/s copy; night two the 128 kbit/s copy beats and retires it; night
    three the 128 copy fails (not yet due) while the 64 copy plays, and the 64 copy stays retired."""
    others = _playing(stations, 12, start=20)  # enough stations that one retirement is no safety stop
    worse = row(2, url=stations.url("/mp3"), name="Radio Example", bitrate=64, votes=800)
    better = row(1, url=stations.url("/mp3"), name="Radio Example HQ", bitrate=128, votes=850)
    failing = {**better, "url": refused_url(host=STATIONS_NAME)}
    for night, rows in ((0, [worse]), (1, [better, worse]), (2, [failing, worse])):
        mirror = Mirror(rows=[*rows, *others])
        with serve_mirror(mirror):
            report = _night(_settings(tmp_path, mirror), NIGHT + timedelta(days=night))
    status = {r["id"]: r["status"] for r in _lines(tmp_path)["at.jsonl"]}
    assert (status[row(1)["stationuuid"]], status[row(2)["stationuuid"]]) == ("active", "retired")
    assert (report.merge.reactivated, report.merge.kept_failing, report.merge.still_retired) == (0, 1, 1)


def test_no_stream_is_checked_before_the_whole_source_is_read(tmp_path: Path, stations: Stations) -> None:
    """The last page never comes, so the first page's stations were read but must not have been checked."""
    mirror = Mirror(rows=_playing(stations, 6), fail_offset=4)
    with serve_mirror(mirror), pytest.raises(SourceUnavailableError):
        _night(_settings(tmp_path, mirror))
    assert (mirror.offsets, stations.asked) == ([0, 4, 0, 4], [])
    assert _history_rows(tmp_path) == 0


def test_a_station_offered_twice_is_checked_once(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=[*_playing(stations, 3), row(2, url=stations.url("/mp3"), votes=10)])
    with serve_mirror(mirror):
        report = _night(_settings(tmp_path, mirror))
    assert (report.filtered, report.checked, report.active) == ({"repeat": 1}, 3, 3)


def test_a_dry_run_writes_nothing_and_keeps_no_history(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    with serve_mirror(mirror):
        report = _night(_settings(tmp_path, mirror), dry_run=True)
    assert (report.dry_run, report.written, report.passed) == (True, False, 3)
    assert list((tmp_path / "data").iterdir()) == []
    assert _history_rows(tmp_path) == 0


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder`` by its relative path, with its bytes."""
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


_NOT_COUNTS = frozenset({"dry_run", "written", "publishable", "elapsed_s"})
"""The envelope fields a dry run and a written night of one input differ in by design; every other field is a count
or the night's own input."""


def test_a_dry_run_reports_the_same_counts_as_the_written_night_and_leaves_the_data_untouched(
    tmp_path: Path, stations: Stations
) -> None:
    """Night two runs dry, then for real, over the same input: every count in both envelopes is equal."""
    first = [
        *_playing(stations, 12),
        row(40, url=stations.url("/mp3"), countrycode="DE", tags="rock", votes=300),
        row(41, url=stations.url("/aac"), codec="AAC", bitrate=48, countrycode="CH", tags="", votes=250),
    ]
    second = [
        *first[:11],
        row(12, url=stations.url("/html"), votes=888),  # passed night one, fails tonight
        *first[12:],
        row(42, url=stations.url("/mp3"), countrycode="DE", tags="jazz,hiphop", votes=200),
        row(43, url=stations.url("/mp3"), name="Station 1 HQ", votes=950),  # a better copy of station 1
    ]
    mirror = Mirror(rows=first)
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        _night(settings)
        mirror.rows = second
        before = _tree(tmp_path / "data")
        dry = _night(settings, NIGHT + timedelta(days=1), dry_run=True)
        assert _tree(tmp_path / "data") == before
        written = _night(settings, NIGHT + timedelta(days=1))
    assert (dry.written, written.written, dry.stopped) == (False, True, False)
    # The written night is no empty one, so the comparison below compares real counts.
    assert min(written.files, written.active, written.retired, written.merge.passed_again) > 0
    assert len(written.countries) > 1
    counted = set(NightReport.model_fields) - _NOT_COUNTS
    assert {name: getattr(dry, name) for name in counted} == {name: getattr(written, name) for name in counted}


def test_a_station_failing_seven_nights_in_a_row_is_retired_on_the_seventh(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=[*_playing(stations, 20), row(30, url=stations.url("/mp3"), votes=60)])
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        _night(settings)
        mirror.rows[-1] = row(30, url=stations.url("/html"), votes=60)
        failing = [_night(settings, NIGHT + timedelta(days=night)) for night in range(1, 7)]
        assert [(r.merge.kept_failing, r.retiring) for r in failing] == [(1, 0)] * 6
        report = _night(settings, NIGHT + timedelta(days=7))
    assert (report.merge.retired_failing, report.retiring, report.stopped) == (1, 1, False)
    retired = [r for r in _lines(tmp_path)["at.jsonl"] if r["status"] == "retired"]
    assert [(r["id"], r["retired_at"]) for r in retired] == [(row(30)["stationuuid"], "2026-12-08")]


def test_a_station_radio_browser_stops_offering_is_retired_the_same_way(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=[*_playing(stations, 20), row(30, url=stations.url("/mp3"), votes=60)])
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror, retire_after_nights=2)
        _night(settings)
        mirror.rows.pop()
        first = _night(settings, NIGHT + timedelta(days=1))
        second = _night(settings, NIGHT + timedelta(days=2))
    assert (first.merge.kept_failing, second.merge.retired_failing) == (1, 1)
    with closing(sqlite3.connect(tmp_path / "state" / "history.sqlite")) as db:
        reasons = db.execute("SELECT reason FROM night WHERE station = ?", (row(30)["stationuuid"],)).fetchall()
    assert sorted(r[0] for r in reasons) == ["not_in_source", "not_in_source", "ok"]


def _reasons(tmp_path: Path, station: int) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(tmp_path / "state" / "history.sqlite")) as db:
        sql = "SELECT night, reason FROM night WHERE station = ? ORDER BY night"
        rows = db.execute(sql, (row(station)["stationuuid"],))
        return [(str(night), str(reason)) for night, reason in rows]


@pytest.mark.parametrize(
    ("change", "reason"),
    [({"hls": 1}, "hls"), ({"codec": "OGG"}, "codec"), ({"bitrate": 32}, "bitrate"), ({"countrycode": ""}, "country")],
)
def test_a_station_still_listed_but_filtered_records_the_filter_s_reason_and_retires_by_it(
    tmp_path: Path, stations: Stations, change: dict[str, object], reason: str
) -> None:
    """``not_in_source`` is for a station radio-browser no longer lists; one it lists but the screen drops
    says why, and those nights count towards its retirement all the same."""
    mirror = Mirror(rows=[*_playing(stations, 20), row(30, url=stations.url("/mp3"), votes=60)])
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror, retire_after_nights=2)
        _night(settings)
        mirror.rows[-1] = row(30, url=stations.url("/mp3"), votes=60, **change)
        first = _night(settings, NIGHT + timedelta(days=1))
        second = _night(settings, NIGHT + timedelta(days=2))
    assert (first.filtered, first.merge.kept_failing, second.merge.retired_failing) == ({reason: 1}, 1, 1)
    assert _reasons(tmp_path, 30) == [("2026-12-01", "ok"), ("2026-12-02", reason), ("2026-12-03", reason)]


def test_a_filtered_station_that_was_never_in_the_library_gets_no_history(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=[*_playing(stations, 3), row(30, url=stations.url("/mp3"), votes=60, hls=1)])
    with serve_mirror(mirror):
        _night(_settings(tmp_path, mirror))
    assert (_reasons(tmp_path, 30), _history_rows(tmp_path)) == ([], 3)


def _cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, object]]:
    code = main(argv, network=NETWORK)
    out = capsys.readouterr().out
    assert out.count("\n") == 1, f"--json-bare prints exactly one line: {out!r}"
    return code, json.loads(out)


def _env(monkeypatch: pytest.MonkeyPatch, mirror_base: str, **values: str) -> None:
    monkeypatch.setenv(f"{ENV_PREFIX}CURATE__MIRRORS", json.dumps([mirror_base]))
    monkeypatch.setenv(f"{ENV_PREFIX}CURATE__RETRY_PAUSE_S", "0")
    for key, value in values.items():
        monkeypatch.setenv(f"{ENV_PREFIX}CURATE__{key.upper()}", value)


def _night_two_fails_every_station(
    tmp_path: Path,
    stations: Stations,
    served: Mirror,
    *,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> list[str]:
    """Night 1 writes five stations; afterwards every one stops playing, the source still listing them.

    ``served`` is a mirror the caller serves for both nights; the second night's argv is returned.
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    _env(monkeypatch, served.base, retire_after_nights="1", page_size="4")
    served.rows[:] = _playing(stations, 5)
    assert _cli(["--json-bare", "run", *dirs, "--night", "2026-12-01"], capsys)[0] == 0
    served.rows[:] = [row(n, url=stations.url("/html"), votes=900 - n) for n in range(1, 6)]
    return [*dirs, "--night", "2026-12-02"]


def test_a_station_whose_host_is_no_valid_dns_name_never_stops_the_night(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two such hosts in radio-browser's own rows are dropped at the screen; two reached on the way (a
    redirect, a playlist entry) fail their own check. The other stations are written, and the night exits 0."""
    mirror = Mirror(
        rows=[
            *_playing(stations, 3),
            row(40, url=f"http://{BAD_HOST}/mp3", votes=80),
            row(41, url=f"http://{LONG_LABEL_HOST}/mp3", votes=79),
            row(42, url=stations.url("/to-bad-host"), votes=78),
            row(43, url=stations.url("/bad-host.pls"), votes=77),
        ]
    )
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror):
        _env(monkeypatch, mirror.base)
        code, envelope = _cli(["--json-bare", "run", *dirs, "--night", "2026-12-01"], capsys)
    assert (code, envelope["ok"]) == (0, True)
    data = envelope["data"]
    assert isinstance(data, dict)
    assert (data["filtered"], data["check_failures"]) == ({"invalid_host": 2}, {"invalid_host": 2})
    assert [r["id"] for r in _lines(tmp_path)["at.jsonl"]] == [row(n)["stationuuid"] for n in range(1, 4)]


RAISING_HOST = "raising.test"
"""The one station name whose check meets an error nobody foresaw: the test's resolver raises it."""

PEER_TEXT = "\x1b[31m" + "p" * 1000
"""An exception message a peer could have put words into: an escape sequence, and far too long for one log line."""


def _network_raising(error: BaseException) -> NightNetwork:
    """``NETWORK``, except that resolving ``RAISING_HOST`` raises ``error``: the check of that one station meets it."""
    inner = loopback_resolver()

    async def resolve(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        if host == RAISING_HOST:
            raise error
        return await inner(host, port)

    guard = AddressGuard(resolve=resolve, allows=NETWORK.guard.allows)
    return NightNetwork(guard=guard, pause=_no_pause, discover=_no_servers, today=NETWORK.today)


def _with_a_raising_station(stations: Stations) -> Mirror:
    raising = stations.url("/mp3").replace(STATIONS_NAME, RAISING_HOST)
    return Mirror(rows=[*_playing(stations, 3), row(50, url=raising, votes=60)])


@dataclass(frozen=True, slots=True)
class _Unforeseen:
    error: Exception
    """What the check of the station on ``RAISING_HOST`` raises."""
    named: str
    """The types its log line must name."""


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(_Unforeseen(RuntimeError(PEER_TEXT), "RuntimeError"), id="RuntimeError"),
        pytest.param(
            _Unforeseen(
                ExceptionGroup(PEER_TEXT, [ValueError("a"), OSError("b"), ValueError("c")]),
                "ExceptionGroup of ValueError, OSError",
            ),
            id="ExceptionGroup",
        ),
    ],
)
def test_a_check_that_raises_an_error_nobody_foresaw_fails_only_its_station(
    tmp_path: Path,
    stations: Stations,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: _Unforeseen,
) -> None:
    """The night finishes and exits 0, the station counts as ``unexpected``, the others are written, and
    one stderr line names the station and the error's type, its message bounded and escaped."""
    mirror = _with_a_raising_station(stations)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror):
        _env(monkeypatch, mirror.base)
        code = main(["--json-bare", "run", *dirs, "--night", "2026-12-01"], network=_network_raising(case.error))
    captured = capsys.readouterr()
    assert code == 0, captured.err
    envelope = json.loads(captured.out)
    assert (envelope["ok"], envelope["data"]["check_failures"]) == (True, {"unexpected": 1})
    assert [r["id"] for r in _lines(tmp_path)["at.jsonl"]] == [row(n)["stationuuid"] for n in range(1, 4)]
    station = str(row(50)["stationuuid"])
    named = [line for line in captured.err.splitlines() if station in line]
    assert len(named) == 1, captured.err
    assert f"raised {case.named} " in named[0]
    assert "\x1b" not in named[0], "the message is written escaped"
    assert "\\x1b" in named[0]
    assert len(named[0]) < 400, "the message is cut, not written whole"
    with closing(sqlite3.connect(tmp_path / "state" / "history.sqlite")) as db:
        recorded = db.execute("SELECT ok, reason FROM night WHERE station = ?", (station,)).fetchall()
    assert recorded == [(0, "unexpected")]


@pytest.mark.parametrize(
    "error",
    [asyncio.CancelledError, KeyboardInterrupt, SystemExit],
    ids=["CancelledError", "KeyboardInterrupt", "SystemExit"],
)
def test_a_cancel_or_an_interrupt_inside_a_check_still_ends_the_night(
    tmp_path: Path, stations: Stations, error: type[BaseException]
) -> None:
    """Only an ordinary exception is the station's failure: a cancel, Ctrl-C or an exit is not caught."""
    mirror = _with_a_raising_station(stations)
    with serve_mirror(mirror), pytest.raises(error):
        options = NightOptions(night=NIGHT, dry_run=True)
        asyncio.run(run_night(_settings(tmp_path, mirror), options, network=_network_raising(error())))


def _newest_night(tmp_path: Path) -> str | None:
    with closing(sqlite3.connect(tmp_path / "state" / "history.sqlite")) as db:
        newest = db.execute("SELECT max(night) FROM night").fetchone()[0]
    return None if newest is None else str(newest)


@dataclass(frozen=True, slots=True)
class _OutOfOrder:
    first: str | None
    """The night run before, if any."""
    second: str
    """The night that must be refused."""
    error: str
    named: tuple[str, ...]
    """The dates the refusal's message must name."""


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(_OutOfOrder(None, "2027-01-01", "NightInFuture", ("2027-01-01", "2026-12-31")), id="after-today"),
        pytest.param(
            _OutOfOrder("2026-12-02", "2026-12-01", "NightBeforeHistory", ("2026-12-01", "2026-12-02")),
            id="before-history",
        ),
    ],
)
def test_a_night_out_of_order_is_refused_before_anything_is_read_or_kept(
    tmp_path: Path,
    stations: Stations,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: _OutOfOrder,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror := Mirror(rows=_playing(stations, 3))):
        _env(monkeypatch, mirror.base)
        if case.first is not None:
            assert _cli(["--json-bare", "run", *dirs, "--night", case.first], capsys)[0] == 0
        before, asked = _lines(tmp_path), len(mirror.offsets)
        code, envelope = _cli(["--json-bare", "run", *dirs, "--night", case.second], capsys)
    assert (code, envelope["ok"], envelope.get("error")) == (2, False, case.error)
    assert all(value in str(envelope["message"]) for value in case.named)
    assert (_lines(tmp_path), len(mirror.offsets)) == (before, asked)
    if case.first is not None:
        assert (_newest_night(tmp_path), _history_rows(tmp_path)) == (case.first, 3)


@pytest.mark.parametrize(
    "nights",
    [
        pytest.param(["2026-12-31"], id="today"),
        pytest.param([None], id="no-night-is-today"),
        pytest.param(["2026-12-02", "2026-12-02"], id="the-same-night-again"),
        pytest.param(["2026-12-01", "2026-12-02"], id="the-next-night"),
    ],
)
def test_a_night_in_order_runs(
    tmp_path: Path,
    stations: Stations,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    nights: list[str | None],
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror := Mirror(rows=_playing(stations, 3))):
        _env(monkeypatch, mirror.base)
        for night in nights:
            argv = ["--json-bare", "run", *dirs] + ([] if night is None else ["--night", night])
            assert _cli(argv, capsys)[0] == 0
    assert _newest_night(tmp_path) == (nights[-1] or TODAY.isoformat())


def test_the_safety_stop_writes_nothing_and_exits_1_with_an_ok_envelope(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """It ran and the answer is no: ok is true, data.stopped says why nothing was written, the exit code is 1."""
    with serve_mirror(mirror := Mirror(rows=[])):
        argv = _night_two_fails_every_station(tmp_path, stations, mirror, monkeypatch=monkeypatch, capsys=capsys)
        before = _lines(tmp_path)
        code, envelope = _cli(["--json-bare", "run", *argv], capsys)
    assert set(envelope) == {"ok", "command", "data"}
    data = envelope["data"]
    assert isinstance(data, dict)
    assert (code, envelope["ok"], envelope["command"]) == (1, True, "curate_stations run")
    assert (data["stopped"], data["written"], data["publishable"]) == (True, False, False)
    assert (data["retiring"], data["active_before"]) == (5, 5)
    counted = {field.name: 0 for field in fields(MergeCounts)} | {"active_before": 5, "retired_failing": 5}
    assert data["merge"] == counted, "the merge counts stay one JSON object, one key per count"
    assert _lines(tmp_path) == before
    assert _history_rows(tmp_path) == 10, "the stop keeps what was measured"


def test_the_safety_stop_passes_for_one_night_when_the_operator_names_the_exact_count(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with serve_mirror(mirror := Mirror(rows=[])):
        argv = _night_two_fails_every_station(tmp_path, stations, mirror, monkeypatch=monkeypatch, capsys=capsys)
        code, envelope = _cli(["--json-bare", "run", *argv, "--accept-retirements", "5"], capsys)
    data = envelope["data"]
    assert isinstance(data, dict)
    assert (code, data["stopped"], data["written"], data["accepted_retirements"]) == (0, False, True, 5)
    assert [r["status"] for r in _lines(tmp_path)["at.jsonl"]] == ["retired"] * 5


@pytest.mark.parametrize("named", ["4", "6", "0"])
def test_any_other_count_of_accepted_retirements_is_refused_and_keeps_nothing(
    tmp_path: Path,
    stations: Stations,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: str,
) -> None:
    with serve_mirror(mirror := Mirror(rows=[])):
        argv = _night_two_fails_every_station(tmp_path, stations, mirror, monkeypatch=monkeypatch, capsys=capsys)
        before = _lines(tmp_path)
        code, envelope = _cli(["--json-bare", "run", *argv, "--accept-retirements", named], capsys)
    assert (code, envelope["ok"], envelope["error"]) == (2, False, "RetirementsNotAccepted")
    assert f"would retire 5, not {named}" in str(envelope["message"])
    assert (_lines(tmp_path), _history_rows(tmp_path)) == (before, 5)


def test_a_source_much_smaller_than_last_night_is_refused_and_records_nothing(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two rows where six stations played: a mirror answering a short list says nothing about the rest."""
    mirror = Mirror(rows=_playing(stations, 6))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror):
        _env(monkeypatch, mirror.base)
        assert _cli(["--json-bare", "run", *dirs, "--night", "2026-12-01"], capsys)[0] == 0
        before = _lines(tmp_path)
        del mirror.rows[2:]
        code, envelope = _cli(["--json-bare", "run", *dirs, "--night", "2026-12-02"], capsys)
    assert (code, envelope["ok"], envelope["error"]) == (2, False, "SourceTooSmall")
    assert "2 rows" in str(envelope["message"])
    assert (_lines(tmp_path), _history_rows(tmp_path)) == (before, 6)


def test_a_source_at_the_fraction_is_enough(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 6))
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror, retire_after_nights=7)
        _night(settings)
        del mirror.rows[3:]
        report = _night(settings, NIGHT + timedelta(days=1))
    assert (report.source_rows, report.written) == (3, True)


def test_a_source_with_no_rows_is_refused_even_on_the_first_night(tmp_path: Path) -> None:
    mirror = Mirror(rows=[])
    with serve_mirror(mirror), pytest.raises(SourceTooSmallError, match="0 rows"):
        _night(_settings(tmp_path, mirror))
    assert list((tmp_path / "data").iterdir()) == []


def test_a_second_night_while_one_runs_is_refused_and_touches_nothing(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "state").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror), (tmp_path / "state" / "curate.lock").open("a") as held:
        _env(monkeypatch, mirror.base)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the night already running
        code, envelope = _cli(["--json-bare", "run", *dirs], capsys)
        assert (code, envelope["ok"], envelope["error"]) == (2, False, "AlreadyRunning")
        assert (mirror.offsets, list((tmp_path / "data").iterdir())) == ([], [])
        assert sorted(p.name for p in (tmp_path / "state").iterdir()) == ["curate.lock"]
        fcntl.flock(held, fcntl.LOCK_UN)
        assert _cli(["--json-bare", "run", *dirs], capsys)[0] == 0, "the lock goes with the night that held it"


def test_a_history_that_is_not_a_database_is_refused_in_the_envelope(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "history.sqlite").write_bytes(b"not a database, " * 64)
    with serve_mirror(mirror):
        _env(monkeypatch, mirror.base)
        dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
        code, envelope = _cli(["--json-bare", "run", *dirs], capsys)
    assert (code, envelope["ok"], envelope["error"]) == (2, False, "DatabaseError")
    assert list((tmp_path / "data").iterdir()) == []


def test_radio_browser_unreachable_exits_2_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    _env(monkeypatch, refused_url(host="127.0.0.1").removesuffix("/mp3"), attempts="2")
    code, envelope = _cli(["--json-bare", "run", "--data-dir", str(tmp_path / "data")], capsys)
    assert (code, envelope["ok"], envelope["error"]) == (2, False, "SourceUnavailableError")
    assert "in 2 attempts" in str(envelope["message"])
    assert list((tmp_path / "data").iterdir()) == []


def test_a_data_directory_that_is_not_there_is_refused_not_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    code, envelope = _cli(["--json-bare", "run", "--data-dir", str(tmp_path / "typo")], capsys)
    assert (code, envelope["error"]) == (2, "SettingsError")
    assert str(envelope["message"]).endswith("typo does not exist: clone the data repo there first")
    assert not (tmp_path / "typo").exists()


def test_a_night_without_a_data_directory_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    code, envelope = _cli(["--json-bare", "run"], capsys)
    assert (code, envelope["error"]) == (2, "SettingsError")
    assert envelope["message"] == "no data directory: give --data-dir or set curate.data_dir"


def test_a_broken_style_table_is_refused_before_anything_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "styles.json").write_text('{"format": 1, "slots": {}}', encoding="utf-8")
    _env(monkeypatch, refused_url(host="127.0.0.1").removesuffix("/mp3"))
    code, envelope = _cli(["--json-bare", "run", "--data-dir", str(tmp_path / "data")], capsys)
    assert (code, envelope["error"]) == (2, "StylesError")
    assert "styles.json must name every slot 11..66 exactly once, got 0" in str(envelope["message"])


def test_a_missing_style_table_beside_existing_stations_is_refused_not_seeded(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The seed is for the very first night: a library without its table has lost it, and the seed's
    numbers would silently renumber the shelves the houses dial."""
    mirror = Mirror(rows=_playing(stations, 3))
    monkeypatch.chdir(tmp_path)
    with serve_mirror(mirror):
        _env(monkeypatch, mirror.base)
        dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
        (tmp_path / "data").mkdir()
        assert _cli(["--json-bare", "run", *dirs, "--night", "2026-12-01"], capsys)[0] == 0
        (tmp_path / "data" / "styles.json").unlink()
        before = _lines(tmp_path)
        code, envelope = _cli(["--json-bare", "run", *dirs, "--night", "2026-12-02"], capsys)
    assert (code, envelope["ok"], envelope["error"], envelope["publishable"]) == (2, False, "StylesMissing", False)
    assert "styles.json" in str(envelope["message"])
    assert (_lines(tmp_path), (tmp_path / "data" / "styles.json").exists()) == (before, False)


def test_what_a_killed_night_left_in_the_data_directory_is_cleared_first(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        _night(settings)
        (tmp_path / "data" / "stations" / ".at.jsonl.tmp").write_text("half", encoding="utf-8")
        (tmp_path / "data" / ".curate-staging" / "stations").mkdir(parents=True)
        report = _night(settings, NIGHT + timedelta(days=1))
    assert (report.written, report.publishable) == (True, True)
    assert sorted(p.name for p in (tmp_path / "data").rglob("*")) == [
        "README.md",
        "at.jsonl",
        "stations",
        "styles.json",
    ]


def test_a_night_after_one_killed_mid_swap_starts_from_last_night_s_library(
    tmp_path: Path, stations: Stations, capsys: pytest.CaptureFixture[str]
) -> None:
    """Killed after last night's stations/ was moved aside and before the new one was in: the next night
    puts it back and merges against it, rather than reading an empty library."""
    mirror = Mirror(rows=_playing(stations, 3))
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        _night(settings)
        data = tmp_path / "data"
        (data / "stations").rename(data / "stations.old")
        (data / "stations.new").mkdir()
        (data / "stations.new" / "at.jsonl").write_text("half a night", encoding="utf-8")
        capsys.readouterr()
        report = _night(settings, NIGHT + timedelta(days=1))
    assert (report.merge.passed_again, report.merge.new, report.active) == (3, 0, 3)
    assert sorted(p.name for p in data.iterdir()) == ["README.md", "stations", "styles.json"]
    assert "last night's stations/ is back in place" in capsys.readouterr().err


def test_votes_crossing_the_world_floor_reach_the_line_and_the_envelope_s_world_count(
    tmp_path: Path, stations: Stations
) -> None:
    """Station 30 (Jazz, slot 21) climbs from 40 votes to 55 and falls to 45: each crossing of the world
    floor rewrites its line, and the envelope's ``world`` count for the shelf follows it."""
    mirror = Mirror(rows=[*_playing(stations, 3), row(30, url=stations.url("/mp3"), votes=40)])
    worlds: list[tuple[int, int]] = []
    votes_on_line: list[object] = []
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        for offset, votes in enumerate((40, 55, 45)):
            mirror.rows[-1] = row(30, url=stations.url("/mp3"), votes=votes)
            report = _night(settings, NIGHT + timedelta(days=offset))
            worlds.append((report.shelves["21"].stations, report.shelves["21"].world))
            votes_on_line.append(_lines(tmp_path)["at.jsonl"][-1]["votes"])
    assert worlds == [(4, 3), (4, 4), (4, 3)]
    assert votes_on_line == [40, 55, 45]


def test_the_vote_move_settings_reach_the_merge(tmp_path: Path, stations: Stations) -> None:
    """``vote_move_percent`` 10 and ``vote_move_votes`` 20, no floor in reach: 150 to 168 is 12 percent
    but 18 votes and keeps the line; 168 to 180 is 30 votes and 20 percent of the line's 150; 180 to
    200 is 20 votes and 11 percent. Under the defaults (25, 10) only the line's 150 would remain, and
    with the two settings swapped the last move (11 percent) would keep 180."""
    mirror = Mirror(rows=[*_playing(stations, 3), row(30, url=stations.url("/mp3"), votes=150)])
    votes_on_line: list[object] = []
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror, vote_move_percent=10, vote_move_votes=20)
        for offset, votes in enumerate((150, 168, 180, 200)):
            mirror.rows[-1] = row(30, url=stations.url("/mp3"), votes=votes)
            _night(settings, NIGHT + timedelta(days=offset))
            votes_on_line.append(_lines(tmp_path)["at.jsonl"][-1]["votes"])
    assert votes_on_line == [150, 150, 180, 200]


def test_a_first_night_puts_the_readme_into_the_data_repo(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    with serve_mirror(mirror):
        report = _night(_settings(tmp_path, mirror))
    assert (report.written, report.readme_written) == (True, True)
    readme = tmp_path / "data" / "README.md"
    assert readme.is_file()
    assert readme.read_bytes() == SEED_README.read_bytes()


def test_a_later_night_leaves_an_edited_readme_alone(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        _night(settings)
        readme = tmp_path / "data" / "README.md"
        readme.write_text("# Our stations\n\nEdited by hand.\n", encoding="utf-8")
        report = _night(settings, NIGHT + timedelta(days=1))
    assert (report.written, report.readme_written) == (True, False)
    assert readme.read_text(encoding="utf-8") == "# Our stations\n\nEdited by hand.\n"


@pytest.mark.parametrize("name", ["README", "readme.txt", "Readme.rst"])
def test_a_readme_under_another_name_counts_as_the_data_repo_s_readme(
    tmp_path: Path, stations: Stations, name: str
) -> None:
    """A data repo created with a README of its own keeps it, whatever it is called."""
    mirror = Mirror(rows=_playing(stations, 3))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / name).write_text("ours\n", encoding="utf-8")
    with serve_mirror(mirror):
        report = _night(_settings(tmp_path, mirror))
    assert (report.written, report.readme_written) == (True, False)
    assert sorted(p.name for p in (tmp_path / "data").iterdir()) == sorted([name, "stations", "styles.json"])


def test_a_limited_dry_run_checks_only_the_first_n_candidates(tmp_path: Path, stations: Stations) -> None:
    """A trial against the real source: --limit caps the stream checks, the whole source is still read."""
    mirror = Mirror(rows=_playing(stations, 5))
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        report = asyncio.run(run_night(settings, NightOptions(night=NIGHT, dry_run=True, limit=2), network=NETWORK))
    assert (report.source_rows, report.checked, report.passed, report.limit) == (5, 2, 2, 2)
    assert stations.asked.count("/mp3") == 2


def test_a_limit_without_a_dry_run_is_refused_before_anything_runs(
    tmp_path: Path, stations: Stations, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A limited night would write a library that checked only part of itself: only a dry run may be limited."""
    mirror = Mirror(rows=_playing(stations, 5))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    dirs = ["--data-dir", str(tmp_path / "data"), "--state-dir", str(tmp_path / "state")]
    with serve_mirror(mirror):
        _env(monkeypatch, mirror.base)
        code, envelope = _cli(["--json-bare", "run", *dirs, "--limit", "2"], capsys)
    assert (code, envelope["ok"], envelope["error"]) == (2, False, "LimitNeedsDryRun")
    assert (mirror.offsets, list((tmp_path / "data").iterdir()), (tmp_path / "state").exists()) == ([], [], False)


def test_only_a_written_night_is_publishable(tmp_path: Path, stations: Stations) -> None:
    mirror = Mirror(rows=_playing(stations, 3))
    with serve_mirror(mirror):
        settings = _settings(tmp_path, mirror)
        dry = _night(settings, dry_run=True)
        written = _night(settings)
    assert (dry.publishable, written.publishable) == (False, True)


def test_a_style_table_of_an_unknown_format_is_refused_naming_both_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "styles.json").write_text('{"format": 2, "shelves": []}', encoding="utf-8")
    _env(monkeypatch, refused_url(host="127.0.0.1").removesuffix("/mp3"))
    code, envelope = _cli(["--json-bare", "run", "--data-dir", str(tmp_path / "data")], capsys)
    assert (code, envelope["error"]) == (2, "StylesError")
    assert str(envelope["message"]).endswith("styles.json: styles.json is format 2, and this reader knows format 1")
