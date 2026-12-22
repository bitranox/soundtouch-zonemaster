"""A station name the house database holds raw, read through every way the store hands a station out.

Names are mended when a library is loaded, and rows written before that rule stay until the data repo
has a new commit. So the raw names here are written past the loader, straight into the table.
"""

import contextlib
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from library_archive import UNPACKED_CAP, Archive, Line, library_of, write_archive

from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.domain.browse import ShelfFilter
from soundtouch_zonemaster.domain.favourites import Favourite
from soundtouch_zonemaster.domain.library import Shelf, ShelfKind, ShelfOrder

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

ORDER = ShelfOrder(house_countries=("AT",), world_floor=50, country_floor=5)
STYLE_11 = Shelf(kind=ShelfKind.STYLE, key="11")
FIRST = Line(n=1, country="AT", votes=900, styles=("11",), name="First")
SECOND = Line(n=2, country="AT", votes=60, styles=("11",), name="Second")
RAW = {FIRST.id: "Rock\n\x1b[2JFM", SECOND.id: "\x1b\x9b\n"}
AS_READ = {FIRST.id: "Rock [2JFM", SECOND.id: SECOND.id}
"""The second name holds nothing that can be printed, so its station is shown by its id."""


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqlHouseStore]:
    """A house holding both stations, both starred, with their raw names in the table."""
    database = tmp_path / "house.sqlite"
    opened = SqlHouseStore(str(database), log=lambda _kind, _text: None)
    opened.open(exclusive=True)
    archive = write_archive(tmp_path / "library.tar.gz", Archive(lines=library_of([FIRST, SECOND])))
    opened.replace_library(archive, sha="a" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)
    for line in (FIRST, SECOND):
        opened.add_favourite(Favourite(station=line.id, shelf=STYLE_11), now=datetime(2026, 12, 22, tzinfo=UTC))
    with contextlib.closing(sqlite3.connect(database)) as raw, raw:
        raw.executemany("UPDATE station SET name = ? WHERE id = ?", [(name, id_) for id_, name in RAW.items()])
    yield opened
    opened.close()


def _dialled(store: SqlHouseStore) -> dict[str, str]:
    picks = [store.resolve_library(number, order=ORDER) for number in ("2111", "2112")]
    return {pick.station.id: pick.station.name for pick in picks if pick is not None}


def _stepped(store: SqlHouseStore) -> dict[str, str]:
    picks = [store.shelf_step(STYLE_11, from_station=line.id, steps=1, order=ORDER) for line in (FIRST, SECOND)]
    return {pick.station.id: pick.station.name for pick in picks if pick is not None}


def _candidates(store: SqlHouseStore) -> dict[str, str]:
    picks = store.shelf_candidates(STYLE_11, after=0, limit=5, order=ORDER)
    return {pick.station.id: pick.station.name for pick in picks}


def _on_a_shelf_page(store: SqlHouseStore) -> dict[str, str]:
    page = store.shelf_page(STYLE_11, only=ShelfFilter(), after=0, limit=5, order=ORDER)
    assert page is not None
    return {row.station.id: row.station.name for row in page.rows}


def _found_by_number(store: SqlHouseStore) -> dict[str, str]:
    hits = [hit for number in ("2111", "2112") for hit in store.search_library(number, limit=5, order=ORDER)]
    return {hit.station.id: hit.station.name for hit in hits}


def _found_by_name(store: SqlHouseStore) -> dict[str, str]:
    """Each by the name it is SHOWN under, the space standing where the newline was included."""
    hits = [hit for query in ("rock [2jfm", SECOND.id) for hit in store.search_library(query, limit=5, order=ORDER)]
    return {hit.station.id: hit.station.name for hit in hits}


def _starred(store: SqlHouseStore) -> dict[str, str]:
    return {row.favourite.station: row.name for row in store.favourites()}


@pytest.mark.parametrize(
    "names_of",
    [_dialled, _stepped, _candidates, _on_a_shelf_page, _found_by_number, _found_by_name, _starred],
    ids=lambda reader: reader.__name__.strip("_"),
)
def test_a_name_stored_raw_is_handed_out_printable(
    store: SqlHouseStore, names_of: Callable[[SqlHouseStore], dict[str, str]]
) -> None:
    assert names_of(store) == AS_READ
