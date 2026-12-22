"""The library as the page browses it: shelf tiles, a shelf page with its filter, the search."""

import asyncio
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from library_archive import UNPACKED_CAP, Archive, Line, library_of, write_archive
from slow_store import SlowStore

from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.adapters.files.store_worker import THREAD_NAME, StoreWorker
from soundtouch_zonemaster.domain.browse import SearchHit, ShelfFilter, ShelfPage, ShelfSummary, fold, query_or_refuse
from soundtouch_zonemaster.domain.library import Shelf, ShelfKind, ShelfOrder

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

ORDER = ShelfOrder(house_countries=("AT",), world_floor=50, country_floor=5)
STYLE_11 = Shelf(kind=ShelfKind.STYLE, key="11")
AT_SHELF = Shelf(kind=ShelfKind.COUNTRY, key="11")
ROCK = [
    Line(n=n, country=country, votes=1000 - n, styles=("11",), name=f"Rock {n}")
    for n, country in enumerate(["AT", "AT", "DE", "DE", "DE", "FR", "FR", "AT", "DE"], start=1)
]
JAZZ_AT = Line(n=20, country="AT", votes=500, styles=("12",), name="Jazz Wien")


def _quiet(_kind: str, _text: str) -> None:
    pass


@pytest.fixture
def store(house_database: str) -> Iterator[SqlHouseStore]:
    opened = SqlHouseStore(house_database, log=_quiet)
    opened.open(exclusive=True)
    yield opened
    opened.close()


def _update(store: SqlHouseStore, tmp_path: Path, stations: Iterable[Line]) -> None:
    archive = write_archive(tmp_path / "lib.tar.gz", Archive(lines=library_of(stations)))
    store.replace_library(archive, sha="a" * 40, order=ORDER, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)


def _page(
    store: SqlHouseStore, shelf: Shelf, only: ShelfFilter | None = None, *, after: int = 0, limit: int = 50
) -> ShelfPage:
    page = store.shelf_page(shelf, only=only or ShelfFilter(), after=after, limit=limit, order=ORDER)
    assert page is not None
    return page


def test_before_the_first_update_the_shelves_are_empty(store: SqlHouseStore) -> None:
    assert store.library_shelves(order=ORDER) == ()
    assert store.shelf_page(STYLE_11, only=ShelfFilter(), after=0, limit=50, order=ORDER) is None


def test_every_named_style_and_every_numbered_country_is_a_tile_with_its_count(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    _update(store, tmp_path, [*ROCK, JAZZ_AT])
    tiles = {(t.shelf.kind, t.shelf.key): (t.number, t.name, t.stations) for t in store.library_shelves(order=ORDER)}
    assert tiles[(ShelfKind.STYLE, "11")] == ("211", "Rock", 9)
    assert tiles[(ShelfKind.STYLE, "12")] == ("212", "Jazz", 1)
    assert tiles[(ShelfKind.COUNTRY, "11")] == ("311", "AT", 4)


def test_a_numbered_country_is_a_tile_or_is_counted_as_left_out(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, [*ROCK, JAZZ_AT])

    def shown(order: ShelfOrder) -> int:
        return sum(tile.shelf.kind is ShelfKind.COUNTRY for tile in store.library_shelves(order=order))

    numbered = shown(ORDER)
    assert (numbered > 1, store.countries_without_a_shelf(order=ORDER)) == (True, 0)
    for floor in (100, 1_000_000):
        higher = replace(ORDER, country_floor=floor)
        assert shown(higher) + store.countries_without_a_shelf(order=higher) == numbered
    assert store.countries_without_a_shelf(order=higher) == numbered, "no station has a million votes"


def test_an_unfiltered_shelf_shows_short_ranks_on_its_top_six_only(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    page = _page(store, STYLE_11)
    assert page.total == 9
    assert [row.short for row in page.rows] == ["2111", "2112", "2113", "2114", "2115", "2116", None, None, None]
    assert [row.station.name for row in page.rows[:3]] == ["Rock 1", "Rock 2", "Rock 8"], "house country first"
    assert page.rows[0].number == "21111"
    assert page.next_after is None


def test_a_style_shelf_filtered_by_country_shows_permanent_numbers_and_the_choices(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    _update(store, tmp_path, ROCK)
    numbers = {row.station.id: row.number for row in _page(store, STYLE_11).rows}
    page = _page(store, STYLE_11, ShelfFilter(country="DE"))
    assert [row.short for row in page.rows] == [None, None, None, None]
    assert [row.number for row in page.rows] == [numbers[row.station.id] for row in page.rows]
    assert {row.station.country for row in page.rows} == {"DE"}
    assert [(facet.value, facet.stations) for facet in page.facets] == [("DE", 4), ("AT", 3), ("FR", 2)]


def test_a_country_shelf_is_filtered_by_style(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, [*ROCK, JAZZ_AT])
    page = _page(store, AT_SHELF, ShelfFilter(style="12"))
    assert [row.station.name for row in page.rows] == ["Jazz Wien"]
    assert [(facet.value, facet.stations) for facet in page.facets] == [("11", 3), ("12", 1)]


def test_a_filter_matching_nothing_is_an_empty_page(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    page = _page(store, STYLE_11, ShelfFilter(country="US"))
    assert (page.total, page.rows, page.next_after) == (0, (), None)


def test_a_filter_meaning_nothing_on_that_shelf_is_refused(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    with pytest.raises(ValueError, match="means nothing"):
        _page(store, STYLE_11, ShelfFilter(style="12"))


def test_pages_follow_each_other_and_the_last_says_so(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    assert _page(store, STYLE_11, limit=4).next_after == 4
    last = _page(store, STYLE_11, after=8, limit=4)
    assert (len(last.rows), last.next_after, last.rows[0].short) == (1, None, None)


def test_a_shelf_nobody_numbered_is_no_page(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    nowhere = Shelf(kind=ShelfKind.COUNTRY, key="66")
    assert store.shelf_page(nowhere, only=ShelfFilter(), after=0, limit=50, order=ORDER) is None


def test_search_finds_a_name_whatever_its_case_and_gives_its_country_number(
    store: SqlHouseStore, tmp_path: Path
) -> None:
    _update(store, tmp_path, [*ROCK, JAZZ_AT])
    [hit] = store.search_library(query_or_refuse("JAZZ"), limit=30, order=ORDER)
    assert (hit.station.name, hit.number[:3], hit.shelf) == ("Jazz Wien", "311", AT_SHELF)


def test_search_keeps_the_best_voted_first_and_stops_at_the_limit(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    hits = store.search_library(fold("rock"), limit=3, order=ORDER)
    assert [hit.station.name for hit in hits] == ["Rock 1", "Rock 2", "Rock 3"]


def test_a_retired_station_is_not_found(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, [Line(n=1, name="Gone FM", status="retired"), Line(n=2, name="Here FM")])
    assert [hit.station.name for hit in store.search_library(fold("fm"), limit=30, order=ORDER)] == ["Here FM"]


def test_a_library_number_finds_its_station(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    [hit] = store.search_library("2111", limit=30, order=ORDER)
    assert (hit.number, hit.station.name, hit.shelf) == ("21111", "Rock 1", STYLE_11)


def test_an_empty_query_finds_nothing(store: SqlHouseStore, tmp_path: Path) -> None:
    _update(store, tmp_path, ROCK)
    assert store.search_library("", limit=30, order=ORDER) == ()


def test_the_service_asks_all_three_off_the_loop_and_hears_the_store_s_answers(
    house_database: str, tmp_path: Path
) -> None:
    """The page reaches the library only through the worker: each answer is the store's, read on its thread."""
    direct = SqlHouseStore(house_database, log=_quiet)
    direct.open(exclusive=True)
    _update(direct, tmp_path, [*ROCK, JAZZ_AT])
    expected = (
        direct.library_shelves(order=ORDER),
        direct.shelf_page(STYLE_11, only=ShelfFilter(country="DE"), after=1, limit=2, order=ORDER),
        direct.search_library(fold("jazz"), limit=30, order=ORDER),
    )
    direct.close()
    slow = SlowStore(SqlHouseStore(house_database, log=_quiet))
    worker = StoreWorker(slow, log=_quiet)

    async def ask() -> tuple[tuple[ShelfSummary, ...], ShelfPage | None, tuple[SearchHit, ...]]:
        await worker.open(exclusive=False)
        try:
            return (
                await worker.library_shelves(order=ORDER),
                await worker.shelf_page(STYLE_11, only=ShelfFilter(country="DE"), after=1, limit=2, order=ORDER),
                await worker.search_library(fold("jazz"), limit=30, order=ORDER),
            )
        finally:
            await worker.close()

    assert asyncio.run(ask()) == expected
    asked = [call for call in slow.calls if call.name in {"library_shelves", "shelf_page", "search_library"}]
    assert [(call.name, call.thread.name) for call in asked] == [
        ("library_shelves", THREAD_NAME),
        ("shelf_page", THREAD_NAME),
        ("search_library", THREAD_NAME),
    ]


_PEAK = textwrap.dedent(
    """
    import sys, tracemalloc
    from pathlib import Path
    sys.path.insert(0, sys.argv[3])
    from library_archive import UNPACKED_CAP, Archive, library_of, many, write_archive
    from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
    from soundtouch_zonemaster.domain.library import ShelfOrder
    order = ShelfOrder(house_countries=("AT",), world_floor=50, country_floor=5)
    root = Path(sys.argv[2])
    store = SqlHouseStore(str(root / "house.sqlite"), log=lambda _k, _t: None)
    store.open(exclusive=True)
    archive = write_archive(root / "lib.tar.gz", Archive(lines=library_of(many(int(sys.argv[1])))))
    store.replace_library(archive, sha="a" * 40, order=order, max_bad_fraction=0.01, max_unpacked_bytes=UNPACKED_CAP)
    store.search_library("no such station", limit=30, order=order)
    tracemalloc.start()
    store.search_library("no such station", limit=30, order=order)
    print(tracemalloc.get_traced_memory()[1])
    store.close()
    """
)


def _search_peak(tmp_path: Path, size: int) -> int:
    root = tmp_path / str(size)
    root.mkdir()
    done = subprocess.run(  # noqa: S603 - argv is sys.executable and fixed text
        [sys.executable, "-c", _PEAK, str(size), str(root), str(Path(__file__).parent)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=300,
    )
    return int(done.stdout.strip())


def test_a_search_holds_a_bounded_amount_whatever_the_size_of_the_library(tmp_path: Path) -> None:
    small, large = _search_peak(tmp_path, 1_000), _search_peak(tmp_path, 8_000)
    assert large < 2 * small + 256 * 1024, f"peak {small} B at 1,000 stations and {large} B at 8,000"
