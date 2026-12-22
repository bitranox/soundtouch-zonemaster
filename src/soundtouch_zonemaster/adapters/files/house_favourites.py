"""The web page's favourites, as rows: one per starred station and shelf, in the order starred.

Two writers cannot race the ``position`` choice: the service holds the store's writer lock and is
the only writer while it runs (``channels import`` is refused then), and every write of the
service goes through the one store thread.
"""

from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, func, insert, select

from ...domain.favourites import MAX_FAVOURITES, Favourite, FavouriteRefusal, FavouriteRefusedError, FavouriteRow
from ...domain.library import Shelf, ShelfKind, StationStatus, library_number_text, stored_station_name
from .house_schema import FAVOURITE, LIBRARY_NUMBER, STATION

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy import ColumnElement
    from sqlalchemy.engine import Connection, RowMapping

__all__ = ["delete_favourite", "read_favourites", "write_favourite"]


def read_favourites(connection: Connection) -> tuple[FavouriteRow, ...]:
    """Every favourite with its permanent number and the station's name, in the order starred.

    The station is joined OUTER: an update deletes every station row and loads only the lines the
    data repo holds now, so a station that left it has no row, while its favourite still counts
    toward ``MAX_FAVOURITES``. An inner join would hide it and the list would read short of full
    while the next star is refused as full. The number join stays inner, because a permanent
    number is never deleted and a favourite is only kept for a station that has one there.
    """
    numbered = and_(
        LIBRARY_NUMBER.c.station == FAVOURITE.c.station,
        LIBRARY_NUMBER.c.shelf_kind == FAVOURITE.c.shelf_kind,
        LIBRARY_NUMBER.c.shelf_key == FAVOURITE.c.shelf_key,
    )
    query = (
        select(
            FAVOURITE.c.station,
            FAVOURITE.c.shelf_kind,
            FAVOURITE.c.shelf_key,
            LIBRARY_NUMBER.c.rank_index,
            STATION.c.name,
            STATION.c.status,
        )
        .select_from(FAVOURITE.join(LIBRARY_NUMBER, numbered).outerjoin(STATION, STATION.c.id == FAVOURITE.c.station))
        .order_by(FAVOURITE.c.position)
        .limit(MAX_FAVOURITES)
    )
    return tuple(_row(found) for found in connection.execute(query).mappings())


def write_favourite(connection: Connection, favourite: Favourite, *, now: datetime) -> None:
    """Star ``favourite``; nothing when it is starred already; refused when full or not on that shelf.

    A station that left the library is not on any shelf: its permanent number stays, but its
    station row is gone, so it is refused like a number that never was. Only a page from before
    the update can still offer it, and the favourite would be listed as dead from the start.
    """
    if connection.execute(select(FAVOURITE.c.position).where(*_is(favourite))).first() is not None:
        return
    shelf = favourite.shelf
    numbered = (
        select(LIBRARY_NUMBER.c.rank_index)
        .join(STATION, STATION.c.id == LIBRARY_NUMBER.c.station)
        .where(
            LIBRARY_NUMBER.c.station == favourite.station,
            LIBRARY_NUMBER.c.shelf_kind == shelf.kind.value,
            LIBRARY_NUMBER.c.shelf_key == shelf.key,
        )
    )
    if connection.execute(numbered).first() is None:
        raise FavouriteRefusedError(FavouriteRefusal.NOT_ON_THE_SHELF, favourite)
    if connection.execute(select(func.count()).select_from(FAVOURITE)).scalar_one() >= MAX_FAVOURITES:
        raise FavouriteRefusedError(FavouriteRefusal.FULL, favourite)
    last = connection.execute(select(func.coalesce(func.max(FAVOURITE.c.position), 0))).scalar_one()
    connection.execute(
        insert(FAVOURITE).values(
            position=int(last) + 1,
            station=favourite.station,
            shelf_kind=shelf.kind.value,
            shelf_key=shelf.key,
            added_at=now.isoformat(),
        )
    )


def delete_favourite(connection: Connection, favourite: Favourite) -> None:
    """Unstar ``favourite``; nothing when it was not starred."""
    connection.execute(delete(FAVOURITE).where(*_is(favourite)))


def _is(favourite: Favourite) -> tuple[ColumnElement[bool], ...]:
    return (
        FAVOURITE.c.station == favourite.station,
        FAVOURITE.c.shelf_kind == favourite.shelf.kind.value,
        FAVOURITE.c.shelf_key == favourite.shelf.key,
    )


def _row(found: RowMapping) -> FavouriteRow:
    shelf = Shelf(kind=ShelfKind(str(found["shelf_kind"])), key=str(found["shelf_key"]))
    station_id, name = str(found["station"]), found["name"]
    return FavouriteRow(
        favourite=Favourite(station=station_id, shelf=shelf),
        number=library_number_text(shelf, int(found["rank_index"])),
        name="" if name is None else stored_station_name(str(name), station_id=station_id),
        active=found["status"] == StationStatus.ACTIVE.value,
    )
