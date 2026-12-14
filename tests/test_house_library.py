"""The station library in the house database: one update in one transaction, and the lookups a dial makes.

Every test runs against a real database, a SQLite file always and PostgreSQL when
``ZONEMASTER_TEST_POSTGRES_URL`` names one, with a real tarball built by ``library_archive``. The
numbers a house gives are the contract here: once given they never change, whatever a later
update does to the station, so most tests run two updates and read the numbers after both.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
import tracemalloc
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from library_archive import (
    TOP,
    UNPACKED_CAP,
    Archive,
    Line,
    gzip_cut_at,
    library_of,
    many,
    member_offset,
    regular,
    styles_json,
    write_archive,
)

from soundtouch_zonemaster.adapters.files.house_library import BATCH_ROWS
from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.adapters.files.store_worker import StoreWorker
from soundtouch_zonemaster.application.errors import StoreError
from soundtouch_zonemaster.domain.library import PickReason, Shelf, ShelfKind, ShelfOrder, StationStatus

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from soundtouch_zonemaster.domain.library import LibraryPick, LibraryReport

ORDER = ShelfOrder(house_countries=("AT",), world_floor=50, country_floor=5)
STYLE_11 = Shelf(kind=ShelfKind.STYLE, key="11")
AT_SHELF = Shelf(kind=ShelfKind.COUNTRY, key="11")

OWN_60 = Line(n=1, country="AT", votes=60)
WORLD_900 = Line(n=2, country="DE", votes=900)
WORLD_40 = Line(n=3, country="FR", votes=40)
OWN_10 = Line(n=4, country="AT", votes=10)
OWN_3 = Line(n=5, country="AT", votes=3)
FIRST_NIGHT = (OWN_60, WORLD_900, WORLD_40, OWN_10, OWN_3)
"""Style 11, house AT: on the shelf AT 60, AT 10 (own, from 5) and DE 900; FR 40 and AT 3 are not."""


@pytest.fixture
def store(house_database: str) -> Iterator[SqlHouseStore]:
    opened = SqlHouseStore(house_database, log=lambda _kind, _text: None)
    opened.open(exclusive=True)
    yield opened
    opened.close()


def _update(store: SqlHouseStore, tmp_path: Path, stations: Iterable[Line], *, sha: str = "a" * 40) -> LibraryReport:
    archive = write_archive(tmp_path / f"{sha}.tar.gz", Archive(lines=library_of(stations)))
    return store.replace_library(archive, sha=sha, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)


def _ids(picks: Iterable[LibraryPick | None]) -> list[str | None]:
    return [None if pick is None else pick.station.id for pick in picks]


def _resolved(store: SqlHouseStore, *numbers: str) -> list[str | None]:
    return _ids(store.resolve_library(number, order=ORDER) for number in numbers)


def test_a_first_update_numbers_each_shelf_in_shelf_order(store: SqlHouseStore, tmp_path: Path) -> None:
    report = _update(store, tmp_path, FIRST_NIGHT)

    assert _resolved(store, "21111", "21112", "21113", "21114") == [OWN_60.id, OWN_10.id, WORLD_900.id, None]
    assert _resolved(store, "2111", "2112", "2113", "2114") == [OWN_60.id, OWN_10.id, WORLD_900.id, None]
    assert _resolved(store, "31111", "31112", "31113") == [OWN_60.id, OWN_10.id, None]
    assert _resolved(store, "3121", "3131") == [WORLD_900.id, WORLD_40.id], "DE and FR have 1 station each: code order"
    assert report.countries_given == 3
    assert [one.text() for one in report.new_countries] == ["AT=311", "DE=312", "FR=313"]


def test_the_report_counts_what_the_update_did(store: SqlHouseStore, tmp_path: Path) -> None:
    report = store.replace_library(
        write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(FIRST_NIGHT))),
        sha="b" * 40,
        order=ORDER,
        max_bad_fraction=0.01,
        max_unpacked_bytes=UNPACKED_CAP,
    )
    assert (report.sha, report.stations, report.bad_lines, report.skipped_members) == ("b" * 40, 5, 0, 1)
    assert (report.numbers_given, report.countries_given) == (3 + 2 + 1 + 1, 3)
    assert report.seconds >= 0


def test_a_short_rank_and_a_permanent_number_name_the_same_station_by_its_permanent_number(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    short = store.resolve_library("2113", order=ORDER)
    exact = store.resolve_library("21113", order=ORDER)
    assert short is not None and exact is not None
    assert (short.dialled, short.permanent, short.why) == ("2113", "21113", PickReason.SHORT)
    assert (exact.dialled, exact.permanent, exact.why) == ("21113", "21113", PickReason.EXACT)
    assert short.station == exact.station
    assert short.station.url == "http://stream2.example.org/live"


def test_numbers_once_given_never_change_and_a_newcomer_gets_the_next_one(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    newcomer = Line(n=6, country="AT", votes=1000)
    report = _update(store, tmp_path, (*FIRST_NIGHT, newcomer), sha="c" * 40)

    assert _resolved(store, "21111", "21112", "21113", "21114") == [OWN_60.id, OWN_10.id, WORLD_900.id, newcomer.id]
    assert _resolved(store, "2111", "2112") == [newcomer.id, OWN_60.id], "the short ranks follow the votes"
    assert report.numbers_given == 2, "one style shelf and one country shelf"


def test_the_status_carries_its_load_time_as_a_time_read_once_from_the_store(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    before = datetime.now(UTC)
    _update(store, tmp_path, FIRST_NIGHT)
    after = datetime.now(UTC)
    status = store.library_status()
    assert status is not None
    assert isinstance(status.loaded_at, datetime)
    assert before <= status.loaded_at <= after


def test_an_unchanged_update_gives_no_number_and_records_the_new_commit(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    again = _update(store, tmp_path, FIRST_NIGHT, sha="d" * 40)
    status = store.library_status()
    assert (again.numbers_given, again.countries_given) == (0, 0)
    assert again.new_countries == ()
    assert status is not None
    assert (status.sha, status.stations, status.bad_lines) == ("d" * 40, 5, 0)


@pytest.mark.parametrize(
    "gone",
    [Line(n=1, country="AT", votes=60, status="retired"), None],
    ids=["retired", "left-the-data"],
)
def test_a_retired_or_vanished_station_dialled_by_its_number_plays_the_shelf_top(
    store: SqlHouseStore, tmp_path: Path, gone: Line | None
) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    later = [one for one in FIRST_NIGHT if one.n != OWN_60.n]
    _update(store, tmp_path, later if gone is None else [*later, gone], sha="e" * 40)

    pick = store.resolve_library("21111", order=ORDER)

    assert pick is not None
    assert (pick.station.id, pick.why, pick.dialled, pick.permanent) == (
        OWN_10.id,
        PickReason.RETIRED_TO_TOP,
        "21111",
        "21112",
    )
    assert _resolved(store, "2111") == [OWN_10.id]


def test_an_active_station_off_its_shelf_still_plays_by_its_number(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    moved = Line(n=2, country="DE", votes=900, styles=("12",))
    _update(store, tmp_path, [moved if one.n == moved.n else one for one in FIRST_NIGHT], sha="f" * 40)

    pick = store.resolve_library("21113", order=ORDER)

    assert pick is not None
    assert (pick.station.id, pick.why, pick.station.status) == (
        WORLD_900.id,
        PickReason.OFF_SHELF,
        StationStatus.ACTIVE,
    )
    assert _resolved(store, "2113") == [None], "it no longer counts among the shelf's top six"


@pytest.mark.parametrize("number", ["21", "211", "31", "21119", "2661", "26611", "3661", "36611", "1", "4111"])
def test_a_number_nobody_was_given_is_no_channel(store: SqlHouseStore, tmp_path: Path, number: str) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    assert store.resolve_library(number, order=ORDER) is None


def test_before_the_first_update_there_is_no_library(store: SqlHouseStore) -> None:
    assert store.library_status() is None
    assert store.resolve_library("2111", order=ORDER) is None
    assert store.shelf_step(STYLE_11, from_station=None, steps=1, order=ORDER) is None
    assert store.shelf_candidates(STYLE_11, after=0, limit=3, order=ORDER) == ()


@pytest.mark.parametrize(
    ("from_station", "steps", "lands_on"),
    [
        (OWN_60.id, 1, OWN_10.id),
        (OWN_10.id, 1, WORLD_900.id),
        (WORLD_900.id, 1, OWN_60.id),
        (OWN_60.id, -1, WORLD_900.id),
        (OWN_10.id, -1, OWN_60.id),
        (OWN_60.id, 4, OWN_10.id),
        (None, 1, OWN_60.id),
        (None, -1, OWN_60.id),
        (WORLD_40.id, 1, OWN_60.id),
    ],
    ids=[
        "next",
        "next-2",
        "wraps-forward",
        "wraps-back",
        "previous",
        "four-steps",
        "none-next",
        "none-back",
        "off-shelf",
    ],
)
def test_a_step_moves_through_the_shelf_in_its_current_order_and_wraps(
    store: SqlHouseStore, tmp_path: Path, from_station: str | None, steps: int, lands_on: str
) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    pick = store.shelf_step(STYLE_11, from_station=from_station, steps=steps, order=ORDER)
    assert pick is not None
    assert pick.station.id == lands_on
    assert pick.dialled == pick.permanent


def test_the_candidates_follow_the_shelf_order_from_a_position_and_never_wrap(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    assert _ids(store.shelf_candidates(STYLE_11, after=1, limit=5, order=ORDER)) == [OWN_10.id, WORLD_900.id]
    assert _ids(store.shelf_candidates(STYLE_11, after=0, limit=1, order=ORDER)) == [OWN_60.id]
    assert store.shelf_candidates(STYLE_11, after=3, limit=5, order=ORDER) == ()
    assert _ids(store.shelf_candidates(AT_SHELF, after=0, limit=5, order=ORDER)) == [OWN_60.id, OWN_10.id]


def _bad(count: int, good: int) -> Archive:
    lines = [Line(n=n, country="AT").line() for n in range(1, good + 1)]
    return Archive(lines={"AT": [*lines, *(["not a station"] * count)]})


def test_one_percent_bad_lines_exactly_is_still_loaded(store: SqlHouseStore, tmp_path: Path) -> None:
    report = store.replace_library(
        write_archive(tmp_path / "a.tar.gz", _bad(1, 99)),
        sha="a" * 40,
        order=ORDER,
        max_bad_fraction=0.01,
        max_unpacked_bytes=UNPACKED_CAP,
    )
    assert (report.stations, report.bad_lines) == (99, 1)


def test_just_over_one_percent_bad_lines_refuses_and_keeps_the_old_library(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    with pytest.raises(StoreError, match=r"1 of 99 lines .*stations/at\.jsonl line 99"):
        store.replace_library(
            write_archive(tmp_path / "bad.tar.gz", _bad(1, 98)),
            sha="9" * 40,
            order=ORDER,
            max_bad_fraction=0.01,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    status = store.library_status()
    assert status is not None
    assert (status.sha, status.stations) == ("a" * 40, 5)
    assert _resolved(store, "21111") == [OWN_60.id]


def test_an_archive_of_only_bad_lines_is_refused_naming_them_not_as_holding_no_station(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    # Every line bad is a damaged library, and the refusal says where the damage starts: "holds no
    # station" would send the reader looking for a missing file that is there.
    _update(store, tmp_path, FIRST_NIGHT)
    with pytest.raises(StoreError) as refused:
        store.replace_library(
            write_archive(tmp_path / "bad.tar.gz", _bad(3, 0)),
            sha="9" * 40,
            order=ORDER,
            max_bad_fraction=0.01,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    assert "holds no station" not in str(refused.value)
    assert re.search(
        r"3 of 3 lines are not station lines.*the first is \S*/stations/at\.jsonl line 1: ", str(refused.value)
    )
    assert _resolved(store, "21111") == [OWN_60.id], "the old library stays"


@pytest.mark.parametrize("votes", [2**31, 2**63], ids=["past-int4", "past-int8"])
def test_a_vote_count_past_what_the_station_table_holds_is_a_bad_line(
    store: SqlHouseStore, tmp_path: Path, votes: int
) -> None:
    # station.votes is a 32-bit integer on PostgreSQL and a 64-bit one on SQLite: a line past
    # either is one bad line of the data repo, never a database error that stands the house down.
    stations = [*(Line(n=n, country="AT") for n in range(1, 201)), Line(n=201, country="AT", votes=votes)]
    report = _update(store, tmp_path, stations)
    assert (report.stations, report.bad_lines) == (200, 1)
    pick = store.resolve_library("3111", order=ORDER)
    assert pick is not None
    assert pick.station.id != Line(n=201).id, "the line past the column's range is not stored"


def test_a_style_table_with_no_style_loads_a_library_with_country_shelves_only(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    # Every slot free: an INSERT with no rows must not reach the database (SQLAlchemy sends an
    # executemany of nothing as one INSERT of default values, which the NOT NULL columns refuse).
    stations = [Line(n=1, country="AT", styles=()), Line(n=2, country="DE", styles=())]
    archive = write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(stations), styles=styles_json({})))
    report = store.replace_library(
        archive, sha="e" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP
    )
    assert (report.stations, report.bad_lines) == (2, 0)
    assert store.resolve_library("2111", order=ORDER) is None, "no style shelf"
    pick = store.resolve_library("3111", order=ORDER)
    assert pick is not None
    assert pick.station.id == Line(n=1).id


def test_a_repeated_station_id_is_a_bad_line_and_the_first_copy_is_kept(store: SqlHouseStore, tmp_path: Path) -> None:
    again_in_at = Line(n=1, country="AT", votes=999, name="Second copy")
    again_in_de = Line(n=1, country="DE", votes=999, name="Third copy")
    stations = [*(Line(n=n, country="AT") for n in range(1, 201)), again_in_at, again_in_de]
    report = _update(store, tmp_path, stations)
    assert (report.stations, report.bad_lines) == (200, 2)
    pick = store.resolve_library("31111", order=ORDER)
    assert pick is not None
    assert (pick.station.id, pick.station.name) == (Line(n=1).id, "Station 1"), "the first line of the id is kept"


def test_a_station_id_repeated_in_a_later_batch_is_a_bad_line_too(store: SqlHouseStore, tmp_path: Path) -> None:
    stations = [*(Line(n=n, country="AT") for n in range(1, BATCH_ROWS + 300)), Line(n=7, country="DE", name="Later")]
    report = _update(store, tmp_path, stations)
    assert (report.stations, report.bad_lines) == (BATCH_ROWS + 299, 1)


@pytest.mark.parametrize(
    ("after_the_batch", "named"),
    [
        (["repeat", *["not a station"] * 9], f"line {BATCH_ROWS + 1}: repeats the station id"),
        (["not a station", "repeat", *["not a station"] * 8], f"line {BATCH_ROWS + 1}: not a station line"),
    ],
    ids=["repeat-first", "bad-line-first"],
)
def test_a_refusal_names_the_earliest_bad_line_though_a_repeat_is_found_later(
    store: SqlHouseStore, tmp_path: Path, after_the_batch: list[str], named: str
) -> None:
    # A repeat of an id from an earlier batch is found when its own batch is written, after the
    # bad lines read beside it: the refusal must still name the line that came first.
    first = [Line(n=n, country="AT").line() for n in range(1, BATCH_ROWS + 1)]
    tail = [Line(n=1, country="AT").line() if text == "repeat" else text for text in after_the_batch]
    archive = write_archive(tmp_path / "a.tar.gz", Archive(lines={"AT": [*first, *tail]}))
    with pytest.raises(StoreError, match=named):
        store.replace_library(
            archive, sha="9" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP
        )


def test_repeated_station_ids_count_toward_the_bad_line_share(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    stations = [*(Line(n=n, country="AT") for n in range(10, 108)), Line(n=10, country="AT")]
    with pytest.raises(StoreError, match=r"1 of 99 lines .*stations/at\.jsonl line 99: repeats the station id of"):
        _update(store, tmp_path, stations, sha="9" * 40)
    status = store.library_status()
    assert status is not None
    assert (status.sha, status.stations) == ("a" * 40, 5), "refused through the share, never a database error"


@pytest.mark.parametrize(
    ("archive", "reason"),
    [
        (Archive(lines={}), "no station"),
        (Archive(lines={"AT": [Line(n=1).line()]}, styles=styles_json(format_=2)), "format"),
        (Archive(lines={"AT": [Line(n=1).line()]}, styles=None), r"styles\.json"),
    ],
    ids=["empty", "style-format-2", "no-style-table"],
)
def test_an_archive_that_is_no_library_refuses_and_keeps_the_old_one(
    store: SqlHouseStore, tmp_path: Path, archive: Archive, reason: str
) -> None:
    _update(store, tmp_path, FIRST_NIGHT)
    with pytest.raises(StoreError, match=reason):
        store.replace_library(
            write_archive(tmp_path / "x.tar.gz", archive),
            sha="9" * 40,
            order=ORDER,
            max_bad_fraction=0.01,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    assert _resolved(store, "21111", "2111") == [OWN_60.id, OWN_60.id]


def test_a_file_that_is_no_tarball_refuses_as_a_store_error(store: SqlHouseStore, tmp_path: Path) -> None:
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(b"<html>rate limited</html>")
    with pytest.raises(StoreError, match="not a readable gzip tarball"):
        store.replace_library(junk, sha="9" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)


def test_an_archive_cut_short_between_two_members_refuses_and_keeps_the_old_library(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    # styles.json first, so the cut leaves a readable style table: the case where only the archive's
    # own end tells a whole library from one with its later countries missing.
    _update(store, tmp_path, FIRST_NIGHT)
    whole = write_archive(
        tmp_path / "whole.tar.gz", Archive(lines=library_of((*FIRST_NIGHT, Line(n=9, country="US"))), styles_first=True)
    )
    tar_bytes, offset = member_offset(whole, f"{TOP}/stations/us.jsonl")
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(gzip_cut_at(tar_bytes, offset))
    with pytest.raises(StoreError, match=r"the library update is refused: cut\.tar\.gz: not a readable gzip tarball"):
        store.replace_library(cut, sha="9" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)
    status = store.library_status()
    assert status is not None
    assert (status.sha, status.stations) == ("a" * 40, 5)


def test_an_update_needs_the_writer_lock(house_database: str, tmp_path: Path) -> None:
    reader = SqlHouseStore(house_database, log=lambda _kind, _text: None)
    reader.open(exclusive=False)
    archive = write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(FIRST_NIGHT)))
    with pytest.raises(StoreError, match="exclusive"):
        reader.replace_library(
            archive, sha="a" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP
        )
    reader.close()


def test_a_value_the_sqlite_driver_cannot_bind_is_a_store_error_not_a_raw_exception(tmp_path: Path) -> None:
    # SQLite's driver raises a bare OverflowError for an int past 64 bits, which no SQLAlchemy
    # error wraps; the record's bounds keep such a value out, and this guard is what holds when
    # one gets past them anyway (a caller handing the store a ShelfOrder of its own).
    store = SqlHouseStore(str(tmp_path / "house.sqlite"), log=lambda _kind, _text: None)
    store.open(exclusive=True)
    try:
        _update(store, tmp_path, FIRST_NIGHT)
        huge = ShelfOrder(house_countries=(), world_floor=2**63, country_floor=5)
        with pytest.raises(StoreError, match=r"house\.sqlite: a value the database cannot take \(OverflowError: "):
            store.resolve_library("2111", order=huge)
    finally:
        store.close()


def test_the_house_countries_decide_which_country_gets_the_first_number(store: SqlHouseStore, tmp_path: Path) -> None:
    order = ShelfOrder(house_countries=("FR",), world_floor=50, country_floor=5)
    archive = write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(FIRST_NIGHT)))
    store.replace_library(archive, sha="a" * 40, order=order, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)
    assert _ids([store.resolve_library("3111", order=order)]) == [WORLD_40.id]


def test_a_house_country_listed_after_every_key_was_given_is_named_as_having_no_number(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    """All 36 country keys went on the first night; a house country listed later has stations and no number."""
    first = [Line(n=n + 1, country=f"Q{chr(65 + n % 26)}" if n < 26 else f"R{chr(65 + n - 26)}") for n in range(36)]
    store.replace_library(
        write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(first))),
        sha="a" * 40,
        order=ShelfOrder(house_countries=(), world_floor=50, country_floor=5),
        max_bad_fraction=0.01,
        max_unpacked_bytes=UNPACKED_CAP,
    )
    later = ShelfOrder(house_countries=("LU", "QA", "XX"), world_floor=50, country_floor=5)
    report = store.replace_library(
        write_archive(tmp_path / "b.tar.gz", Archive(lines=library_of([*first, Line(n=99, country="LU")]))),
        sha="b" * 40,
        order=later,
        max_bad_fraction=0.01,
        max_unpacked_bytes=UNPACKED_CAP,
    )
    assert report.new_countries == ()
    assert report.house_countries_without_number == ("LU", "XX"), "QA has had its number since the first night"


def test_a_skipped_member_is_counted_and_does_not_refuse(store: SqlHouseStore, tmp_path: Path) -> None:
    archive = Archive(lines=library_of(FIRST_NIGHT), extra=[regular("stations-0123abc/notes/x.txt", b"x")])
    report = store.replace_library(
        write_archive(tmp_path / "a.tar.gz", archive),
        sha="a" * 40,
        order=ORDER,
        max_bad_fraction=0.01,
        max_unpacked_bytes=UNPACKED_CAP,
    )
    assert report.skipped_members == 2


async def test_through_the_worker_an_update_is_queued_when_asked_and_a_lookup_after_it_sees_it(
    house_database: str, tmp_path: Path
) -> None:
    """The service reaches the library only through the worker: the update is a write, queued at the
    call, so a lookup asked for after it is answered from the new library, never the old one."""
    worker = StoreWorker(SqlHouseStore(house_database, log=lambda _kind, _text: None), log=lambda _kind, _text: None)
    await worker.open(exclusive=True)
    archive = write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(FIRST_NIGHT)))
    try:
        update = worker.replace_library(
            archive, sha="a" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP
        )
        pick = await worker.resolve_library("2111", order=ORDER)
        report = await update
        stepped = await worker.shelf_step(STYLE_11, from_station=OWN_60.id, steps=1, order=ORDER)
        tried = await worker.shelf_candidates(STYLE_11, after=2, limit=3, order=ORDER)
        status = await worker.library_status()
    finally:
        await worker.close()
    assert (report.stations, _ids([pick, stepped]), _ids(tried)) == (5, [OWN_60.id, OWN_10.id], [WORLD_900.id])
    assert status is not None
    assert status.sha == "a" * 40


# Memory: the update holds one batch, whatever the library's size.

_CHILD = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
    from soundtouch_zonemaster.domain.library import ShelfOrder
    store = SqlHouseStore(sys.argv[1], log=lambda _kind, _text: None)
    store.open(exclusive=True)
    order = ShelfOrder(house_countries=("AT",), world_floor=50, country_floor=5)
    store.replace_library(
        Path(sys.argv[2]), sha="a" * 40, order=order, max_bad_fraction=0.01, max_unpacked_bytes=512 * 1024 * 1024
    )
    store.close()
    """
)

_LAUNCHER = textwrap.dedent(
    """
    import os, subprocess, sys
    child = subprocess.Popen([sys.executable, "-c", sys.argv[1], *sys.argv[2:]])
    _pid, status, usage = os.wait4(child.pid, 0)
    if status:
        sys.exit(f"the measured child ended with wait status {status}")
    print(usage.ru_maxrss)
    """
)
"""A small process that starts the measured child and reports its peak RSS: a child started
straight from pytest would inherit pytest's own peak in ``ru_maxrss`` across the exec."""


def _child_peak_kib(tmp_path: Path, size: int) -> int:
    archive = write_archive(tmp_path / f"lib{size}.tar.gz", Archive(lines=library_of(many(size))))
    database = tmp_path / f"house{size}.sqlite"
    done = subprocess.run(  # noqa: S603 - our own interpreter on our own scripts
        [sys.executable, "-c", _LAUNCHER, _CHILD, str(database), str(archive)],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=300,
    )
    return int(done.stdout.strip())


def _traced_peak(house_database: str, tmp_path: Path, size: int) -> int:
    archive = write_archive(tmp_path / f"lib{size}.tar.gz", Archive(lines=library_of(many(size))))
    store = SqlHouseStore(house_database, log=lambda _kind, _text: None)
    store.open(exclusive=True)
    tracemalloc.start()
    try:
        store.replace_library(
            archive, sha="a" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP
        )
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        store.close()
    return peak


@pytest.mark.os_linux
def test_an_update_holds_one_batch_whatever_the_size_of_the_library(tmp_path: Path) -> None:
    """Peak memory of the update at 1,000 and at 10,000 stations, measured two ways: the Python heap
    by tracemalloc, and the whole process by its peak RSS (KiB on Linux) in a child of its own.
    Ten times the stations may not take noticeably more of either."""
    warm = tmp_path / "warm"
    warm.mkdir()
    _traced_peak(str(warm / "house.sqlite"), warm, 200)
    small, large = (_traced_peak(str(tmp_path / f"h{size}.sqlite"), tmp_path, size) for size in (1_000, 10_000))
    assert large < small * 1.5, f"traced peak {small} B at 1,000 stations, {large} B at 10,000"

    rss_small, rss_large = (_child_peak_kib(tmp_path, size) for size in (1_000, 10_000))
    assert rss_large < rss_small + 16 * 1024, f"peak RSS {rss_small} KiB at 1,000 stations, {rss_large} KiB at 10,000"
