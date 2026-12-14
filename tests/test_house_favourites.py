"""The web page's favourite stations, as rows: kept by number, refused when full, never duplicated."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from library_archive import UNPACKED_CAP, Archive, Line, library_of, many, write_archive

from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.adapters.files.store_worker import StoreWorker
from soundtouch_zonemaster.domain.favourites import MAX_FAVOURITES, Favourite, FavouriteRefusal, FavouriteRefusedError
from soundtouch_zonemaster.domain.library import Shelf, ShelfKind, ShelfOrder

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

ORDER = ShelfOrder(house_countries=("AT",), world_floor=50, country_floor=5)
STYLE_11 = Shelf(kind=ShelfKind.STYLE, key="11")
STYLE_12 = Shelf(kind=ShelfKind.STYLE, key="12")
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
ONE = Line(n=1, country="AT", votes=60, styles=("11",), name="First")
TWO = Line(n=2, country="DE", votes=900, styles=("11",), name="Second")


def _quiet(_kind: str, _text: str) -> None:
    pass


@pytest.fixture
def store(house_database: str) -> Iterator[SqlHouseStore]:
    opened = SqlHouseStore(house_database, log=_quiet)
    opened.open(exclusive=True)
    yield opened
    opened.close()


def _update(store: SqlHouseStore, tmp_path: Path, stations: Iterable[Line], *, sha: str = "a" * 40) -> None:
    archive = write_archive(tmp_path / f"{sha}.tar.gz", Archive(lines=library_of(stations)))
    store.replace_library(archive, sha=sha, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)


def _on_its_style(line: Line) -> Favourite:
    return Favourite(station=line.id, shelf=Shelf(kind=ShelfKind.STYLE, key=line.styles[0]))


def test_a_favourite_shows_its_permanent_number_and_name(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, (ONE, TWO))
    store.add_favourite(Favourite(station=TWO.id, shelf=STYLE_11), now=NOW)
    [row] = store.favourites()
    assert (row.favourite.station, row.number, row.name, row.active) == (TWO.id, "21112", "Second", True)


def test_adding_a_favourite_twice_keeps_one(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, (ONE,))
    store.add_favourite(_on_its_style(ONE), now=NOW)
    store.add_favourite(_on_its_style(ONE), now=NOW)
    assert [row.favourite for row in store.favourites()] == [_on_its_style(ONE)]


def test_a_station_with_no_number_on_that_shelf_is_refused(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, (ONE,))
    with pytest.raises(FavouriteRefusedError) as caught:
        store.add_favourite(Favourite(station=ONE.id, shelf=STYLE_12), now=NOW)
    assert caught.value.refusal is FavouriteRefusal.NOT_ON_THE_SHELF
    assert store.favourites() == ()


def test_the_101st_favourite_is_refused_as_full(store: SqlHouseStore, tmp_path: Path) -> None:
    lines = list(many(MAX_FAVOURITES + 1))
    _update(store, tmp_path, lines)
    for line in lines[:MAX_FAVOURITES]:
        store.add_favourite(_on_its_style(line), now=NOW)
    with pytest.raises(FavouriteRefusedError) as caught:
        store.add_favourite(_on_its_style(lines[MAX_FAVOURITES]), now=NOW)
    assert caught.value.refusal is FavouriteRefusal.FULL
    assert len(store.favourites()) == MAX_FAVOURITES


def test_favourites_keep_the_order_they_were_added_in(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, (ONE, TWO))
    store.add_favourite(_on_its_style(TWO), now=NOW)
    store.add_favourite(_on_its_style(ONE), now=NOW)
    assert [row.favourite.station for row in store.favourites()] == [TWO.id, ONE.id]


def test_a_retired_favourite_keeps_its_number_and_says_so(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, (ONE, TWO))
    store.add_favourite(_on_its_style(TWO), now=NOW)
    retired = Line(n=2, country="DE", votes=900, styles=("11",), name="Second", status="retired")
    _update(store, tmp_path, (ONE, retired), sha="b" * 40)
    [row] = store.favourites()
    assert (row.number, row.active) == ("21112", False)


def test_a_favourite_whose_station_left_the_library_stays_listed(store: SqlHouseStore, tmp_path: Path) -> None:
    """An update deletes every station row and loads only the new archive's lines, so a station
    that left the data repo (or whose line came back unreadable) has no row afterwards. Its
    favourite still counts toward the cap, so it must still be listed, or the list reads short of
    full while the next star is refused as full."""
    _update(store, tmp_path, (ONE, TWO))
    store.add_favourite(_on_its_style(TWO), now=NOW)
    _update(store, tmp_path, (ONE,), sha="b" * 40)
    rows = [(row.favourite.station, row.number, row.name, row.active) for row in store.favourites()]
    assert rows == [(TWO.id, "21112", "", False)]


def test_a_station_that_left_the_library_cannot_be_starred(store: SqlHouseStore, tmp_path: Path) -> None:
    """Its permanent number stays, but the station does not: only a page from before the update
    can still offer it, and starring it would add a dead entry the list then shows as inactive."""
    _update(store, tmp_path, (ONE, TWO))
    _update(store, tmp_path, (ONE,), sha="b" * 40)
    with pytest.raises(FavouriteRefusedError) as caught:
        store.add_favourite(_on_its_style(TWO), now=NOW)
    assert caught.value.refusal is FavouriteRefusal.NOT_ON_THE_SHELF
    assert store.favourites() == ()


def test_a_favourite_whose_station_left_still_counts_toward_the_cap(store: SqlHouseStore, tmp_path: Path) -> None:
    """The list and the cap count the same rows: a full house reads full even with a station gone."""
    lines = list(many(MAX_FAVOURITES + 1))
    _update(store, tmp_path, lines)
    for line in lines[:MAX_FAVOURITES]:
        store.add_favourite(_on_its_style(line), now=NOW)
    _update(store, tmp_path, lines[1:], sha="b" * 40)
    listed = store.favourites()
    assert (len(listed), listed[0].name, listed[0].active) == (MAX_FAVOURITES, "", False)
    with pytest.raises(FavouriteRefusedError) as caught:
        store.add_favourite(_on_its_style(lines[MAX_FAVOURITES]), now=NOW)
    assert caught.value.refusal is FavouriteRefusal.FULL


def test_removing_a_favourite_twice_is_harmless(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, (ONE,))
    store.add_favourite(_on_its_style(ONE), now=NOW)
    store.remove_favourite(_on_its_style(ONE))
    store.remove_favourite(_on_its_style(ONE))
    assert store.favourites() == ()


async def test_through_the_worker_a_refusal_reaches_whoever_asked(house_database: str, tmp_path: Path) -> None:
    direct = SqlHouseStore(house_database, log=_quiet)
    direct.open(exclusive=True)
    _update(direct, tmp_path, (ONE,))
    direct.close()
    worker = StoreWorker(SqlHouseStore(house_database, log=_quiet), log=_quiet)
    await worker.open(exclusive=True)
    try:
        await worker.add_favourite(_on_its_style(ONE), now=NOW)
        with pytest.raises(FavouriteRefusedError):
            await worker.add_favourite(Favourite(station=ONE.id, shelf=STYLE_12), now=NOW)
        assert [row.number for row in await worker.favourites()] == ["21111"]
    finally:
        await worker.close()
