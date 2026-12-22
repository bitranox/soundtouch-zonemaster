"""The library as the web page browses it: shelf tiles, a shelf page with its filter, the search.

Read-only, and every query is bounded by the caller's limit or by the 72 possible shelves. The
search is a streaming pass in Python because SQLite folds only ASCII case and the library holds
Cyrillic and accented names: it reads rows in batches, best-voted first, keeps a station when its
folded name holds the query, and stops at the limit, so it holds one batch and the hits.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import and_, func, select

from ...domain.browse import Facet, SearchHit, ShelfFilter, ShelfPage, ShelfRow, ShelfSummary, fold
from ...domain.channellist import reserved_for_the_library
from ...domain.library import SHORT_RANKS, Shelf, ShelfKind, library_number_text, stored_station_name
from .house_library import active_station, library_station, on_a_style_shelf, resolve, standing_on
from .house_schema import COUNTRY_NUMBER, LIBRARY_NUMBER, STATION, STATION_STYLE, STYLE

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement, Select
    from sqlalchemy.engine import Connection, RowMapping

    from ...domain.library import LibraryStation, ShelfOrder
    from .house_library import Standing

__all__ = ["ShelfWindow", "countries_without_a_shelf", "library_shelves", "search_library", "shelf_page"]

_SCAN_BATCH: Final = 500
"""Rows fetched per round trip of the search scan; the scan holds one batch at most."""


@dataclass(frozen=True, slots=True)
class ShelfWindow:
    """Which part of a shelf one page shows: narrowed by ``only``, from place ``after``, ``limit`` rows.

    The three travel together from the store's ``shelf_page`` to the query, so they are one record
    rather than three more parameters (ruff ``PLR0913``).
    """

    only: ShelfFilter
    after: int
    limit: int


def library_shelves(connection: Connection, *, order: ShelfOrder) -> tuple[ShelfSummary, ...]:
    """Every named style shelf in slot order, then in number order every country shelf a station stands on.

    A style with no station is a tile with 0; a country with a number and no station at or over the
    country floor is no tile. Each tile carries how many active numbered stations stand on it.
    """
    style_numbered = and_(
        LIBRARY_NUMBER.c.shelf_kind == ShelfKind.STYLE.value,
        LIBRARY_NUMBER.c.shelf_key == STATION_STYLE.c.slot,
        LIBRARY_NUMBER.c.station == STATION.c.id,
    )
    style_counts = {
        str(slot): int(count)
        for slot, count in connection.execute(
            select(STATION_STYLE.c.slot, func.count())
            .select_from(
                STATION_STYLE.join(STATION, STATION.c.id == STATION_STYLE.c.station).join(
                    LIBRARY_NUMBER, style_numbered
                )
            )
            .where(active_station(), on_a_style_shelf(order))
            .group_by(STATION_STYLE.c.slot)
        )
    }
    countries = connection.execute(_country_tiles(order).order_by(COUNTRY_NUMBER.c.number))
    styles = connection.execute(select(STYLE.c.slot, STYLE.c.name).order_by(STYLE.c.slot))
    tiles = [
        _summary(Shelf(kind=ShelfKind.STYLE, key=str(slot)), name=str(name), stations=style_counts.get(str(slot), 0))
        for slot, name in styles
    ]
    tiles += [
        _summary(Shelf(kind=ShelfKind.COUNTRY, key=str(key)), name=str(code), stations=int(count))
        for key, code, count in countries
    ]
    return tuple(tiles)


def countries_without_a_shelf(connection: Connection, *, order: ShelfOrder) -> int:
    """How many countries have a number and are no tile of :func:`library_shelves`."""
    shown = select(_country_tiles(order).subquery().c.number)
    query = select(func.count()).select_from(COUNTRY_NUMBER).where(COUNTRY_NUMBER.c.number.not_in(shown))
    return int(connection.execute(query).scalar_one())


def _country_tiles(order: ShelfOrder) -> Select[Any, Any, int]:
    """Every country shelf a station stands on: its number, its code and how many stand there."""
    country_numbered = and_(
        LIBRARY_NUMBER.c.shelf_kind == ShelfKind.COUNTRY.value,
        LIBRARY_NUMBER.c.shelf_key == COUNTRY_NUMBER.c.number,
        LIBRARY_NUMBER.c.station == STATION.c.id,
    )
    return (
        select(COUNTRY_NUMBER.c.number, COUNTRY_NUMBER.c.country, func.count(STATION.c.id))
        .select_from(
            COUNTRY_NUMBER.join(STATION, STATION.c.country == COUNTRY_NUMBER.c.country).join(
                LIBRARY_NUMBER, country_numbered
            )
        )
        .where(active_station(), STATION.c.votes >= order.country_floor)
        .group_by(COUNTRY_NUMBER.c.number, COUNTRY_NUMBER.c.country)
    )


def shelf_page(connection: Connection, shelf: Shelf, *, window: ShelfWindow, order: ShelfOrder) -> ShelfPage | None:
    """One page of ``shelf`` in its order, as ``window`` says; None for a shelf with no name or number."""
    only, after = window.only, window.after
    name = _shelf_name(connection, shelf)
    if name is None:
        return None
    if not only.fits(shelf):
        message = f"the filter {only!r} means nothing on shelf {shelf.kind.value}{shelf.key}"
        raise ValueError(message)
    standing, ordered_by = standing_on(shelf, order)
    whole = _count(connection, standing)
    narrowed = standing.where(*_narrowing(only)) if only.narrows else standing
    total = _count(connection, narrowed) if only.narrows else whole
    found = connection.execute(narrowed.order_by(*ordered_by).offset(after).limit(window.limit)).mappings().all()
    rows = tuple(_row(row, shelf, place=after + index, ranked=not only.narrows) for index, row in enumerate(found))
    shown = after + len(rows)
    return ShelfPage(
        summary=_summary(shelf, name=name, stations=whole),
        only=only,
        total=total,
        facets=_facets(connection, standing, shelf),
        rows=rows,
        next_after=shown if shown < total else None,
    )


def search_library(connection: Connection, folded: str, *, limit: int, order: ShelfOrder) -> tuple[SearchHit, ...]:
    """Active numbered stations whose folded name holds ``folded``, best-voted first.

    A library number finds its station instead, the way the dial resolves it.
    """
    if not folded:
        return ()
    if reserved_for_the_library(folded):
        pick = resolve(connection, folded, order=order)
        return () if pick is None else (SearchHit(number=pick.permanent, station=pick.station, shelf=pick.shelf),)
    query = (
        select(STATION.c.id, STATION.c.name, STATION.c.url, STATION.c.country, STATION.c.status)
        .where(active_station(), STATION.c.id.in_(select(LIBRARY_NUMBER.c.station)))
        .order_by(STATION.c.votes.desc(), STATION.c.id)
        .execution_options(yield_per=_SCAN_BATCH)
    )
    stations: list[LibraryStation] = []
    result = connection.execute(query)
    try:
        for row in result.mappings():
            # Searched as it is shown: a newline stored in a name is a space to whoever reads it.
            if folded in fold(stored_station_name(str(row["name"]), station_id=str(row["id"]))):
                stations.append(library_station(row))
                if len(stations) == limit:
                    break
    finally:
        result.close()
    return _hits(connection, stations)


def _summary(shelf: Shelf, *, name: str, stations: int) -> ShelfSummary:
    return ShelfSummary(shelf=shelf, number=f"{shelf.kind.value}{shelf.key}", name=name, stations=stations)


def _shelf_name(connection: Connection, shelf: Shelf) -> str | None:
    if shelf.kind is ShelfKind.STYLE:
        query = select(STYLE.c.name).where(STYLE.c.slot == shelf.key)
    else:
        query = select(COUNTRY_NUMBER.c.country).where(COUNTRY_NUMBER.c.number == shelf.key)
    found = connection.execute(query).scalar_one_or_none()
    return str(found) if found else None


def _count(connection: Connection, standing: Standing) -> int:
    return int(connection.execute(select(func.count()).select_from(standing.subquery())).scalar_one())


def _narrowing(only: ShelfFilter) -> tuple[ColumnElement[bool], ...]:
    if only.country is not None:
        return (STATION.c.country == only.country,)
    if only.style is not None:
        return (STATION.c.id.in_(select(STATION_STYLE.c.station).where(STATION_STYLE.c.slot == only.style)),)
    return ()


def _facets(connection: Connection, standing: Standing, shelf: Shelf) -> tuple[Facet, ...]:
    """The filter's choices for the whole shelf, most stations first, then by value."""
    members = standing.subquery()
    if shelf.kind is ShelfKind.STYLE:
        query = select(members.c.country, func.count()).group_by(members.c.country)
    else:
        query = (
            select(STATION_STYLE.c.slot, func.count())
            .select_from(members.join(STATION_STYLE, STATION_STYLE.c.station == members.c.id))
            .group_by(STATION_STYLE.c.slot)
        )
    counted = [(str(value), int(count)) for value, count in connection.execute(query)]
    return tuple(
        Facet(value=value, stations=count) for value, count in sorted(counted, key=lambda pair: (-pair[1], pair[0]))
    )


def _row(found: RowMapping, shelf: Shelf, *, place: int, ranked: bool) -> ShelfRow:
    short = library_number_text(shelf, place + 1) if ranked and place < SHORT_RANKS else None
    number = library_number_text(shelf, int(found["rank_index"]))
    return ShelfRow(number=number, short=short, station=library_station(found))


def _hits(connection: Connection, stations: list[LibraryStation]) -> tuple[SearchHit, ...]:
    """Each station with one number and that number's shelf: its country shelf when it has one, else
    its first style shelf."""
    if not stations:
        return ()
    rows = connection.execute(
        select(
            LIBRARY_NUMBER.c.station,
            LIBRARY_NUMBER.c.shelf_kind,
            LIBRARY_NUMBER.c.shelf_key,
            LIBRARY_NUMBER.c.rank_index,
        )
        .where(LIBRARY_NUMBER.c.station.in_([station.id for station in stations]))
        .order_by(LIBRARY_NUMBER.c.shelf_kind.desc(), LIBRARY_NUMBER.c.shelf_key, LIBRARY_NUMBER.c.rank_index)
    )
    found: dict[str, tuple[str, Shelf]] = {}
    for station_id, kind, key, rank_index in rows:
        shelf = Shelf(kind=ShelfKind(str(kind)), key=str(key))
        found.setdefault(str(station_id), (library_number_text(shelf, int(rank_index)), shelf))
    return tuple(
        SearchHit(number=found[station.id][0], station=station, shelf=found[station.id][1]) for station in stations
    )
