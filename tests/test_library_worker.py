"""The service keeping its station library current: once a day, and never at the zone's expense.

The worker is driven at its port seam: a fake ``LibraryFetch`` stands in for GitHub, and the
store is the real one on SQLite and PostgreSQL (``house_database``), through the same store worker
the service uses. Nothing of the service's own internals is replaced; the tests set the settle time
to 0 through the options and subclass the service with two public doors onto the worker, the way a
test of the start subclasses it to ask a second round.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from library_archive import TOP, Archive, Line, library_of, regular, write_archive
from service_log import recording_into
from slow_store import SlowStore

from soundtouch_zonemaster.application.errors import LibraryFetchError
from soundtouch_zonemaster.application.options import ServiceOptions
from soundtouch_zonemaster.application.zone_service import ZoneService
from soundtouch_zonemaster.composition import build_production, open_house_store
from soundtouch_zonemaster.domain.library import (
    UNPACK_RATIO,
    LibraryDeadlines,
    is_stale,
    seconds_until_minute,
    update_minute_for,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from soundtouch_zonemaster.application.ports import HouseStore
    from soundtouch_zonemaster.domain.logfn import LogFn
    from soundtouch_zonemaster.domain.secret import Secret

SHA_A = "a" * 40
SHA_B = "b" * 40
LINES = (Line(n=1, country="AT", votes=60), Line(n=2, country="DE", votes=900))


class FakeLibrary:
    """GitHub as the worker sees it: a sha, and an archive written where it is asked to be."""

    def __init__(self, archive: bytes | None, *, sha: str = SHA_A) -> None:
        self.sha = sha
        self.archive = archive
        self.fails: LibraryFetchError | None = None
        self.stalls = False
        self.asked = 0
        self.downloaded: list[Path] = []
        self.download_started = asyncio.Event()

    async def latest(self) -> str:
        self.asked += 1
        if self.fails is not None:
            raise self.fails
        return self.sha

    async def download(self, sha: str, dest: Path) -> int:
        self.downloaded.append(dest)
        assert sha == self.sha
        assert self.archive is not None
        dest.write_bytes(self.archive[: len(self.archive) // 2])
        self.download_started.set()
        if self.stalls:
            try:
                await asyncio.Event().wait()
            finally:
                dest.unlink(missing_ok=True)
        dest.write_bytes(self.archive)
        return len(self.archive)


class _Opener:
    """The ``open_library_fetch`` port, handing out one fake and recording what it was asked for."""

    def __init__(self, library: FakeLibrary) -> None:
        self.library = library
        self.opened: list[tuple[str, int, LibraryDeadlines]] = []

    def __call__(self, repo: str, *, cap_bytes: int, deadlines: LibraryDeadlines) -> FakeLibrary:
        self.opened.append((repo, cap_bytes, deadlines))
        return self.library


class _LibraryService(ZoneService):
    """The service with a way to start its library worker, and to run one update.

    Nothing else changes: both methods go through the methods the running service calls.
    """

    async def update_once(self) -> None:
        """One update, as the worker runs it every day."""
        await self._update_the_library()

    async def keep_current(self) -> None:
        """The worker itself, from the start of a run."""
        await self._keep_the_library_current()

    def daily_wait(self, now: datetime) -> float:
        """The wait the worker's daily loop sleeps from ``now`` before its next update."""
        return self._seconds_to_the_next_update(now)


def _archive_bytes(tmp_path: Path, lines: tuple[Line, ...] = LINES) -> bytes:
    return write_archive(tmp_path / "source.tar.gz", Archive(lines=library_of(lines))).read_bytes()


def _options(database: str, **library: float) -> ServiceOptions:
    """The record a house with no settle time makes; ``library`` sets further ``library_*`` fields."""
    settings: dict[str, float] = {"library_settle_s": 0.0, **library}
    return replace(ServiceOptions(bind_ip="192.0.2.1", device_id="AABBCC0000A1", database=database), **settings)


async def _opened(
    database: str,
    opener: _Opener,
    logs: list[str],
    *,
    options: ServiceOptions | None = None,
    store_fails: frozenset[str] = frozenset(),
    store_raises: Mapping[str, Exception] | None = None,
) -> _LibraryService:
    """A service on the real store, opened exclusive as ``run`` opens it; the caller closes it.

    ``store_fails`` names store calls that raise ``StoreError`` instead (``SlowStore.fails``), and
    ``store_raises`` store calls that raise an exception of another type (``SlowStore.raises``),
    both injected at the ``open_store`` port the service takes its store through.
    """

    def _open_store(database: str, *, password: Secret | None, log: LogFn) -> HouseStore:
        store = SlowStore(open_house_store(database, password=password, log=log))
        store.fails = set(store_fails)
        store.raises = dict(store_raises or {})
        return store

    ports = replace(build_production().zone_ports, open_library_fetch=opener, open_store=_open_store)
    built = _LibraryService(options or _options(database), log=recording_into(logs), ports=ports)
    await built.store.open(exclusive=True)
    return built


def _library_lines(logs: list[str]) -> list[str]:
    return [line for line in logs if line.startswith("library: ")]


async def test_an_empty_house_is_given_the_library_at_start(house_database: str, tmp_path: Path) -> None:
    opener = _Opener(FakeLibrary(_archive_bytes(tmp_path)))
    logs: list[str] = []
    service = await _opened(house_database, opener, logs)
    try:
        worker = asyncio.create_task(service.keep_current())
        await _eventually(lambda: bool(_library_lines(logs)))
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert opener.opened == [
        ("bitranox/soundtouch-zonemaster-stations", 50 * 1024 * 1024, LibraryDeadlines(latest_s=30.0, download_s=600.0))
    ]
    assert status is not None
    assert (status.sha, status.stations) == (SHA_A, 2)
    # Four numbers: both stations on style shelf 11, and each on its own country's shelf.
    assert _library_lines(logs) == [
        "library: 2 stations from aaaaaaa, 4 new numbers, 0 bad lines",
        "library: country numbers given for good: AT=311, DE=312",
        "library: country numbers given by station count, because library.house_countries is not set",
    ]
    assert not opener.library.downloaded[0].parent.exists(), "the staging directory is gone once the library is in"


async def test_a_later_update_names_only_the_countries_it_numbered(house_database: str, tmp_path: Path) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        await service.update_once()
        library.sha = SHA_B
        library.archive = _archive_bytes(tmp_path, lines=(*LINES, Line(n=3, country="FR", votes=70)))
        await service.update_once()
    finally:
        await service.store.close()
    assert _library_lines(logs)[3:] == [
        "library: 3 stations from bbbbbbb, 2 new numbers, 0 bad lines",
        "library: country numbers given for good: FR=313",
        "library: country numbers given by station count, because library.house_countries is not set",
    ]
    assert sum("given for good" in line for line in _library_lines(logs)) == 2, "the first update and FR's"


async def test_an_update_giving_no_country_number_says_nothing_of_the_house_order(
    house_database: str, tmp_path: Path
) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        await service.update_once()
        library.sha = SHA_B
        await service.update_once()
    finally:
        await service.store.close()
    assert _library_lines(logs) == [
        "library: 2 stations from aaaaaaa, 4 new numbers, 0 bad lines",
        "library: country numbers given for good: AT=311, DE=312",
        "library: country numbers given by station count, because library.house_countries is not set",
        "library: 2 stations from bbbbbbb, 0 new numbers, 0 bad lines",
    ]


async def test_a_house_country_with_no_country_number_is_named_on_every_update(
    house_database: str, tmp_path: Path
) -> None:
    """A typo, or a code the data spells otherwise, would otherwise cost the house its number in silence."""
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    options = replace(_options(house_database), library_house_countries=("XX", "AT"))
    service = await _opened(house_database, _Opener(library), logs, options=options)
    try:
        await service.update_once()
        library.sha = SHA_B
        await service.update_once()
    finally:
        await service.store.close()
    assert _library_lines(logs) == [
        "library: 2 stations from aaaaaaa, 4 new numbers, 0 bad lines",
        "library: country numbers given for good: AT=311, DE=312",
        "library: house countries with no country number: XX",
        "library: 2 stations from bbbbbbb, 0 new numbers, 0 bad lines",
        "library: house countries with no country number: XX",
    ]


async def test_house_countries_that_all_have_stations_add_no_line(house_database: str, tmp_path: Path) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    options = replace(_options(house_database), library_house_countries=("DE", "AT"))
    service = await _opened(house_database, _Opener(library), logs, options=options)
    try:
        await service.update_once()
    finally:
        await service.store.close()
    assert _library_lines(logs) == [
        "library: 2 stations from aaaaaaa, 4 new numbers, 0 bad lines",
        "library: country numbers given for good: DE=311, AT=312",
    ]


async def test_an_unchanged_sha_downloads_nothing(house_database: str, tmp_path: Path) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        await service.update_once()
        await service.update_once()
    finally:
        await service.store.close()
    assert len(library.downloaded) == 1
    assert _library_lines(logs)[-1] == "library: still at aaaaaaa, nothing to update"


async def test_a_refused_update_keeps_the_library_and_says_so_once(house_database: str, tmp_path: Path) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        await service.update_once()
        library.sha = SHA_B
        library.archive = _archive_bytes(tmp_path, lines=())
        await service.update_once()
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert status is not None
    assert (status.sha, status.stations) == (SHA_A, 2), "the library the house had"
    refusals = _library_lines(logs)[3:]  # after the first update's three lines
    assert len(refusals) == 1
    assert refusals[0].startswith("library: not updated, keeping aaaaaaa: ")
    assert "holds no station" in refusals[0]
    assert not any(path.parent.exists() for path in library.downloaded), "a refused archive leaves nothing behind"


async def test_a_data_repo_that_cannot_be_reached_is_one_line_and_nothing_else(
    house_database: str, tmp_path: Path
) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    library.fails = LibraryFetchError("example/stations: the newest commit did not arrive within 30 s")
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        await service.update_once()
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert status is None
    assert library.downloaded == []
    assert _library_lines(logs) == [
        "library: not updated, keeping no library yet: example/stations: the newest commit did not arrive within 30 s"
    ]


async def test_a_store_that_cannot_say_what_library_it_holds_is_one_line_and_nothing_else(
    house_database: str, tmp_path: Path
) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs, store_fails=frozenset({"library_status"}))
    try:
        await service.update_once()
    finally:
        await service.store.close()
    assert library.downloaded == []
    assert _library_lines(logs) == [
        "library: not updated, keeping the library it holds: simulated: the house database refused library_status"
    ]


async def test_a_store_error_at_the_start_check_leaves_the_worker_running(house_database: str, tmp_path: Path) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs, store_fails=frozenset({"library_status"}))
    try:
        worker = asyncio.create_task(service.keep_current())
        await _eventually(lambda: bool(_library_lines(logs)))
        await asyncio.sleep(0.1)
        still_running = not worker.done()
        worker.cancel()
        outcome = await asyncio.gather(worker, return_exceptions=True)
    finally:
        await service.store.close()
    assert still_running, f"the worker ended on a store error: {outcome}"
    assert len(_library_lines(logs)) == 1
    assert _library_lines(logs)[0].startswith("library: not updated, keeping the library it holds: ")


@pytest.mark.parametrize(("max_archive_mb", "kept"), [(1, False), (2, True)], ids=["1-mib-refuses", "2-mib-reads"])
async def test_the_unpacked_cap_follows_the_archive_setting(
    house_database: str, tmp_path: Path, max_archive_mb: int, *, kept: bool
) -> None:
    # 20 MiB unpacked: past what a 1 MiB archive may unpack to, within what a 2 MiB one may. Raising
    # max_archive_mb, as its own config text advises for a grown library, must raise both caps.
    padding = regular(f"{TOP}/padding.bin", bytes(20 * 1024 * 1024))
    archive = write_archive(tmp_path / "source.tar.gz", Archive(lines=library_of(LINES), extra=[padding]))
    logs: list[str] = []
    options = _options(house_database, library_max_archive_mb=max_archive_mb)
    service = await _opened(house_database, _Opener(FakeLibrary(archive.read_bytes())), logs, options=options)
    try:
        await service.update_once()
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert (status is not None) is kept, _library_lines(logs)
    if not kept:
        assert f"unpacks to more than {1024 * 1024 * UNPACK_RATIO} bytes" in _library_lines(logs)[0]


async def test_a_store_breaking_in_a_way_it_never_names_is_one_line_and_the_worker_goes_on(
    house_database: str, tmp_path: Path
) -> None:
    # The worker runs beside the zone, and anything leaving it stands the house down: an exception
    # of a type nobody listed is still one "not updated" line, naming its type and its words.
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    broken = OverflowError("Python int too large to convert to SQLite INTEGER")
    service = await _opened(house_database, _Opener(library), logs, store_raises={"replace_library": broken})
    try:
        worker = asyncio.create_task(service.keep_current())
        await _eventually(lambda: bool(_library_lines(logs)) or worker.done())
        await asyncio.sleep(0.1)
        still_running = not worker.done()
        worker.cancel()
        outcome = await asyncio.gather(worker, return_exceptions=True)
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert still_running, f"the worker ended on an unnamed store error: {outcome}"
    assert _library_lines(logs) == [
        "library: not updated, keeping no library yet: OverflowError: Python int too large to convert to SQLite INTEGER"
    ]
    assert status is None, "the library stays as it was"
    assert not any(path.parent.exists() for path in library.downloaded), "the staging directory is gone"


async def test_a_staging_directory_that_cannot_be_made_is_one_line_and_nothing_else(
    house_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The system's temporary directory is the external edge here: pointing it at a directory that
    # does not exist makes mkdtemp fail with an OSError, as a full /tmp or an exhausted tmpfs does.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "no-such-directory"))
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        worker = asyncio.create_task(service.keep_current())
        await _eventually(lambda: bool(_library_lines(logs)))
        await asyncio.sleep(0.1)
        still_running = not worker.done()
        worker.cancel()
        outcome = await asyncio.gather(worker, return_exceptions=True)
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert still_running, f"the worker ended on a failed mkdtemp: {outcome}"
    assert status is None
    assert library.downloaded == []
    # The reason's tail is the OS's own words for the failure, which differ between systems.
    assert len(_library_lines(logs)) == 1
    assert _library_lines(logs)[0].startswith(
        "library: not updated, keeping no library yet: no staging directory for the download: "
    )


async def test_a_stop_during_the_download_ends_at_once_and_leaves_no_staging_file(
    house_database: str, tmp_path: Path
) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    library.stalls = True
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        worker = asyncio.create_task(service.keep_current())
        await asyncio.wait_for(library.download_started.wait(), timeout=10)
        started = time.monotonic()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        elapsed = time.monotonic() - started
        status = await service.store.library_status()
    finally:
        await service.store.close()
    assert elapsed < 0.5, f"a stop waited {elapsed:.2f} s on a download"
    assert status is None
    assert not library.downloaded[0].parent.exists(), "a stopped download leaves no staging directory"


async def test_a_library_loaded_within_the_day_is_not_fetched_again_at_start(
    house_database: str, tmp_path: Path
) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(house_database, _Opener(library), logs)
    try:
        await service.update_once()
        worker = asyncio.create_task(service.keep_current())
        await asyncio.sleep(0.3)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    finally:
        await service.store.close()
    assert library.asked == 1, "the start found a fresh library and waited for its minute"


async def test_the_configured_settle_time_holds_the_first_update_back(house_database: str, tmp_path: Path) -> None:
    library = FakeLibrary(_archive_bytes(tmp_path))
    logs: list[str] = []
    service = await _opened(
        house_database, _Opener(library), logs, options=_options(house_database, library_settle_s=0.6)
    )
    try:
        started = time.monotonic()
        worker = asyncio.create_task(service.keep_current())
        await asyncio.sleep(0.3)
        asked_early = library.asked
        await _eventually(lambda: library.asked > 0)
        waited = time.monotonic() - started
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    finally:
        await service.store.close()
    assert asked_early == 0, "the data repo was asked before the settle time was over"
    assert 0.6 <= waited < 5.0, f"the settle time was 0.6 s and the first ask came after {waited:.2f} s"


async def test_the_configured_deadlines_and_cap_reach_the_data_repo_opener(house_database: str, tmp_path: Path) -> None:
    opener = _Opener(FakeLibrary(_archive_bytes(tmp_path)))
    options = replace(
        _options(house_database, library_latest_deadline_s=12.5, library_download_deadline_s=345.0),
        library_max_archive_mb=3,
    )
    service = await _opened(house_database, opener, [], options=options)
    await service.store.close()
    assert opener.opened == [
        ("bitranox/soundtouch-zonemaster-stations", 3 * 1024 * 1024, LibraryDeadlines(latest_s=12.5, download_s=345.0))
    ]


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(240, 30.0), (241, 90.0), (None, None)],
    ids=["minute-240", "minute-241", "derived"],
)
async def test_the_configured_update_minute_decides_the_daily_wait(
    house_database: str, tmp_path: Path, configured: int | None, expected: float | None
) -> None:
    now = datetime.fromisoformat("2026-12-13T03:59:30+01:00")
    options = replace(_options(house_database), library_update_minute=configured)
    service = await _opened(house_database, _Opener(FakeLibrary(_archive_bytes(tmp_path))), [], options=options)
    await service.store.close()
    derived = seconds_until_minute(now, update_minute_for("AABBCC0000A1"))
    assert derived not in {30.0, 90.0}, "the control: the derived minute is neither configured one"
    assert service.daily_wait(now) == (derived if expected is None else expected)


async def _eventually(condition: Callable[[], bool], *, within_s: float = 10.0) -> None:
    deadline = time.monotonic() + within_s
    while not condition():
        assert time.monotonic() < deadline, "the worker did not get there in time"
        await asyncio.sleep(0.02)


# --- when the update runs: the domain's three answers -------------------------------------------------


def test_a_house_s_update_minute_comes_from_its_device_id_and_stays_inside_the_day() -> None:
    minutes = {update_minute_for(f"AABBCC{n:06X}") for n in range(2000)}
    assert minutes <= set(range(1440))
    assert len(minutes) > 1000, "houses spread over the day rather than meeting in one minute"
    assert update_minute_for("AABBCC0000A1") == update_minute_for("aabbcc0000a1")


@pytest.mark.parametrize(
    ("now", "minute", "expected"),
    [
        ("2026-12-13T03:59:30+01:00", 240, 30.0),
        ("2026-12-13T04:00:00+01:00", 240, 86400.0),
        ("2026-12-13T04:00:30+01:00", 240, 86400.0 - 30.0),
        ("2026-12-13T23:59:00+01:00", 0, 60.0),
    ],
    ids=["before", "at", "after", "past-midnight"],
)
def test_the_wait_runs_to_the_next_time_the_minute_comes_round(now: str, minute: int, expected: float) -> None:
    assert seconds_until_minute(datetime.fromisoformat(now), minute) == expected


@pytest.mark.parametrize(
    ("loaded_at", "stale"),
    [
        (datetime(2026, 12, 13, 12, 0, tzinfo=UTC) - timedelta(hours=23, minutes=59), False),
        (datetime(2026, 12, 13, 12, 0, tzinfo=UTC) - timedelta(days=1), True),
        (datetime(2026, 12, 13, 12, 0, tzinfo=UTC) + timedelta(hours=1), True),
        (None, True),
    ],
    ids=["within-a-day", "a-day", "in-the-future", "unreadable"],
)
def test_a_library_is_stale_from_a_day_old_and_when_its_time_cannot_be_believed(
    loaded_at: datetime | None, stale: bool
) -> None:
    assert is_stale(loaded_at, now=datetime(2026, 12, 13, 12, 0, tzinfo=UTC)) is stale
