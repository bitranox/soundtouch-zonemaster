"""The station library, as rows: replaced whole by an update, and read one pick at a time by a dial.

Two kinds of table. ``station``, ``station_style`` and ``style`` are the data repo as it is now:
an update deletes them and fills them again from the archive, in the caller's ONE transaction, so
a refused update (too many bad lines, an archive that is no library, any database error) rolls
back and the house keeps the library it had. ``country_number`` and ``library_number`` are what
this house GAVE, and they are only ever appended to: a number once given never changes and is
never given again, whatever a later update does to its station.

The update streams the archive (``station_archive``) and inserts in batches of :data:`BATCH_ROWS`,
so it holds one batch whatever the library's size. A station id that a line already used is a bad
line, counted toward the share of bad lines an update stands, and the first line keeps the id:
within a batch the batch itself tells, and against the batches before it one ``SELECT`` per batch
asks the table, so nothing grows with the library. Numbers are given set-based, one
``INSERT ... SELECT`` per kind of shelf: every station on a shelf that has no number there yet
gets the next ranks after the shelf's highest, in the shelf's order (``ROW_NUMBER``), starting at
rank 7 because ranks 1 to 6 are the short ranks.

A shelf's ORDER is the domain's ``shelf_sort_key`` written as SQL: the house's own countries
first, each part by votes, the id breaking a tie. Which stations stand on a style shelf is the
domain's ``on_style_shelf`` written as SQL. ``tests/test_house_library.py`` holds each pair to the
same answers.
"""

import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy import and_, case, delete, func, insert, literal, or_, select

from ...application.errors import StoreError
from ...domain.library import (
    SHORT_RANKS,
    CountryNumber,
    LibraryPick,
    LibraryReport,
    LibraryStation,
    LibraryStatus,
    PickReason,
    Shelf,
    ShelfKind,
    StationStatus,
    country_numbering,
    house_countries_without_number,
    is_short_rank,
    library_number_text,
    parse_library_number,
    stored_station_name,
)
from .house_schema import COUNTRY_NUMBER, LIBRARY_META, LIBRARY_NUMBER, STATION, STATION_STYLE, STYLE
from .station_archive import ArchiveError, BadLine, SkippedMember, StationLine, library_lines, styles_of
from .station_line import StationRecord, StyleFormatError, StyleTable

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import ColumnElement, FromClause, Select
    from sqlalchemy.engine import Connection, RowMapping

    from ...domain.library import ShelfOrder

__all__ = [
    "BATCH_ROWS",
    "Standing",
    "active_station",
    "candidates",
    "library_station",
    "on_a_style_shelf",
    "replace_library",
    "resolve",
    "standing_on",
    "status",
    "step",
]

BATCH_ROWS: Final = 500
"""Station rows inserted per statement: what the update holds at most, whatever the library's size."""

_META_ROW: Final = 1
_NUMBER_COLUMNS: Final = ("shelf_kind", "shelf_key", "rank_index", "station", "given_at")

type _Order = tuple[ColumnElement[object], ...]
type Standing = Select[tuple[object, ...]]
"""The active stations standing on one shelf with their rank there, as a query not yet ordered."""


@dataclass(slots=True)
class _Loaded:
    """What streaming the archive into the tables counted."""

    stations: int = 0
    bad_lines: int = 0
    skipped_members: int = 0
    first_bad: BadLine | None = None
    first_bad_at: int = -1
    """Where ``first_bad`` came in the archive: a repeated id from an earlier batch is found later."""

    def note_bad(self, line: BadLine, *, at: int) -> None:
        """Count ``line``, the archive's ``at``-th item, keeping the earliest as the one a refusal names."""
        self.bad_lines += 1
        if self.first_bad is None or at < self.first_bad_at:
            self.first_bad, self.first_bad_at = line, at


def replace_library(  # noqa: PLR0913 - the transaction, the archive, and the five facts of one update
    connection: Connection,
    archive: Path,
    *,
    sha: str,
    order: ShelfOrder,
    max_bad_fraction: float,
    max_unpacked_bytes: int,
    where: str,
    now: datetime,
) -> LibraryReport:
    """Replace the library with ``archive``'s and give the new numbers. The caller holds the transaction.

    Refuses with ``StoreError``, leaving the caller to roll back, when the archive is not a
    readable library, unpacks to more than ``max_unpacked_bytes``, holds no station, or holds more
    than ``max_bad_fraction`` bad lines.
    """
    started = time.monotonic()
    table = _style_table(archive, where=where, max_unpacked_bytes=max_unpacked_bytes)
    for old in (STATION_STYLE, STATION, STYLE):
        connection.execute(delete(old))
    styles = [{"slot": slot, "name": style.name} for slot, style in table.filled()]
    if styles:
        # An executemany of no rows is sent as one INSERT of default values, which NOT NULL refuses.
        connection.execute(insert(STYLE), styles)
    loaded = _load_stations(connection, archive, where=where, max_unpacked_bytes=max_unpacked_bytes)
    _refuse_a_damaged_library(loaded, max_bad_fraction=max_bad_fraction, where=where)
    given_at = now.isoformat()
    countries = _number_the_countries(connection, counts=_active_counts(connection), order=order)
    numbers_given = _number_the_style_shelves(connection, order=order, given_at=given_at)
    numbers_given += _number_the_country_shelves(connection, order=order, given_at=given_at)
    seconds = time.monotonic() - started
    connection.execute(delete(LIBRARY_META))
    connection.execute(
        insert(LIBRARY_META).values(
            id=_META_ROW,
            sha=sha,
            loaded_at=given_at,
            stations=loaded.stations,
            bad_lines=loaded.bad_lines,
            seconds=seconds,
        )
    )
    return LibraryReport(
        sha=sha,
        stations=loaded.stations,
        bad_lines=loaded.bad_lines,
        skipped_members=loaded.skipped_members,
        numbers_given=numbers_given,
        new_countries=countries.new,
        house_countries_without_number=countries.house_countries_without_number,
        seconds=seconds,
    )


def status(connection: Connection) -> LibraryStatus | None:
    """The library the house holds now, or ``None`` before the first update."""
    found = connection.execute(select(LIBRARY_META)).mappings().first()
    if found is None:
        return None
    return LibraryStatus(
        sha=str(found["sha"]),
        loaded_at=_time_with_a_zone(str(found["loaded_at"])),
        stations=int(found["stations"]),
        bad_lines=int(found["bad_lines"]),
        seconds=float(found["seconds"]),
    )


def _time_with_a_zone(text: str) -> datetime | None:
    """The stored ISO 8601 text as a time, or ``None`` for text that is no time with a zone."""
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def resolve(connection: Connection, number: str, *, order: ShelfOrder) -> LibraryPick | None:
    """The station ``number`` plays now, or ``None`` for a number that names none.

    A short rank plays the shelf's current #1 to #6. A permanent number plays its station: a
    retired one, or one that left the data repo, plays the shelf's current #1 instead; an active one
    that no longer stands on the shelf plays anyway.
    """
    parsed = parse_library_number(number)
    if parsed is None:
        return None
    shelf = parsed.shelf
    if is_short_rank(parsed):
        found = connection.execute(_members(shelf, order).offset(parsed.rank_index - 1).limit(1)).mappings().first()
        return None if found is None else _pick(found, shelf, dialled=number, why=PickReason.SHORT)
    station_id = connection.execute(
        select(LIBRARY_NUMBER.c.station).where(
            LIBRARY_NUMBER.c.shelf_kind == shelf.kind.value,
            LIBRARY_NUMBER.c.shelf_key == shelf.key,
            LIBRARY_NUMBER.c.rank_index == parsed.rank_index,
        )
    ).scalar_one_or_none()
    if station_id is None:
        return None
    standing = connection.execute(_members(shelf, order).where(STATION.c.id == station_id)).mappings().first()
    if standing is not None:
        return _pick(standing, shelf, dialled=number, why=PickReason.EXACT)
    active = connection.execute(select(STATION).where(STATION.c.id == station_id, active_station())).mappings().first()
    if active is not None:
        return _pick(active, shelf, dialled=number, why=PickReason.OFF_SHELF, rank_index=parsed.rank_index)
    top = connection.execute(_members(shelf, order).limit(1)).mappings().first()
    return None if top is None else _pick(top, shelf, dialled=number, why=PickReason.RETIRED_TO_TOP)


def step(
    connection: Connection, shelf: Shelf, *, from_station: str | None, steps: int, order: ShelfOrder
) -> LibraryPick | None:
    """The station ``steps`` places from ``from_station`` in the shelf's current order, wrapping.

    A station that does not stand on the shelf (or none) starts at the shelf's #1, whichever way
    the step goes. ``None`` only for an empty shelf. The pick's ``dialled`` is the station's own
    number there, because a step dials nothing.
    """
    standing, ordered_by = standing_on(shelf, order)
    total = connection.execute(select(func.count()).select_from(standing.subquery())).scalar_one()
    if not total:
        return None
    position = _position(connection, standing, ordered_by, from_station)
    target = 0 if position is None else (position + steps) % total
    found = connection.execute(standing.order_by(*ordered_by).offset(target).limit(1)).mappings().one()
    return _pick(found, shelf, dialled=None, why=PickReason.EXACT)


def candidates(
    connection: Connection, shelf: Shelf, *, after: int, limit: int, order: ShelfOrder
) -> tuple[LibraryPick, ...]:
    """Up to ``limit`` stations of the shelf in its current order, after its first ``after``; never wrapping.

    Each pick's ``dialled`` is the station's own number; a caller standing in for a number the
    person dialled keeps that number itself.
    """
    rows = connection.execute(_members(shelf, order).offset(after).limit(limit)).mappings().all()
    return tuple(_pick(found, shelf, dialled=None, why=PickReason.EXACT) for found in rows)


def _style_table(archive: Path, *, where: str, max_unpacked_bytes: int) -> StyleTable:
    try:
        return styles_of(archive, max_unpacked_bytes=max_unpacked_bytes)
    except StyleFormatError as exc:
        message = (
            f"{where}: the library update is refused: styles.json is in a format this version does not read ({exc})"
        )
        raise StoreError(message) from exc
    except ArchiveError as exc:
        message = f"{where}: the library update is refused: {exc}"
        raise StoreError(message) from exc


type _Batch = dict[str, tuple[int, StationLine]]
"""The batch's lines by station id, each with where it came in the archive."""


def _load_stations(connection: Connection, archive: Path, *, where: str, max_unpacked_bytes: int) -> _Loaded:
    loaded = _Loaded()
    batch: _Batch = {}
    try:
        for at, item in enumerate(library_lines(archive, max_unpacked_bytes=max_unpacked_bytes)):
            if isinstance(item, StationLine):
                if item.record.id in batch:
                    loaded.note_bad(_repeated(item), at=at)
                    continue
                batch[item.record.id] = (at, item)
                if len(batch) >= BATCH_ROWS:
                    _flush(connection, batch, loaded)
            elif isinstance(item, SkippedMember):
                loaded.skipped_members += 1
            else:
                loaded.note_bad(item, at=at)
    except ArchiveError as exc:
        message = f"{where}: the library update is refused: {exc}"
        raise StoreError(message) from exc
    _flush(connection, batch, loaded)
    return loaded


def _flush(connection: Connection, batch: _Batch, loaded: _Loaded) -> None:
    """Insert the batch's stations whose id no earlier batch took, count the rest as bad, empty the batch."""
    if not batch:
        return
    taken = set(connection.execute(select(STATION.c.id).where(STATION.c.id.in_(list(batch)))).scalars())
    kept: list[StationRecord] = []
    for station_id, (at, line) in batch.items():
        if station_id in taken:
            loaded.note_bad(_repeated(line), at=at)
        else:
            kept.append(line.record)
    if kept:
        connection.execute(insert(STATION), [_station_row(record) for record in kept])
        styles = [{"slot": slot, "station": record.id} for record in kept for slot in sorted(set(record.styles))]
        if styles:
            connection.execute(insert(STATION_STYLE), styles)
    loaded.stations += len(kept)
    batch.clear()


def _repeated(line: StationLine) -> BadLine:
    return BadLine(
        member=line.member,
        line_number=line.line_number,
        reason=f"repeats the station id of an earlier line ({line.record.id})",
    )


def _station_row(record: StationRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "name": record.name,
        "url": record.url,
        "codec": record.codec.value,
        "bitrate": record.bitrate,
        "country": record.country,
        "votes": record.votes,
        "homepage": record.homepage,
        "favicon": record.favicon,
        "status": record.status.value,
        "retired_at": None if record.retired_at is None else record.retired_at.isoformat(),
    }


def _refuse_a_damaged_library(loaded: _Loaded, *, max_bad_fraction: float, where: str) -> None:
    """Refuse too many bad lines first, naming the first; only an archive with no line at all holds no station.

    An archive whose every line is bad is the extreme of the first case, so it is told where its
    damage starts rather than that it holds nothing.
    """
    lines = loaded.stations + loaded.bad_lines
    first = loaded.first_bad
    if first is not None and loaded.bad_lines > max_bad_fraction * lines:
        message = (
            f"{where}: the library update is refused: {loaded.bad_lines} of {lines} lines are not station "
            f"lines, more than {max_bad_fraction:.0%}; the first is {first.member} line {first.line_number}: "
            f"{first.reason}"
        )
        raise StoreError(message)
    if not loaded.stations:
        message = f"{where}: the library update is refused: the archive holds no station"
        raise StoreError(message)


def active_station() -> ColumnElement[bool]:
    """A station the data repo still lists as active: the only kind a shelf, a dial or a search reaches."""
    return STATION.c.status == StationStatus.ACTIVE.value


def _own(order: ShelfOrder) -> ColumnElement[bool]:
    return STATION.c.country.in_(order.house_countries)


def on_a_style_shelf(order: ShelfOrder) -> ColumnElement[bool]:
    """``domain.library.on_style_shelf`` as SQL."""
    return or_(
        and_(_own(order), STATION.c.votes >= order.country_floor),
        and_(~_own(order), STATION.c.votes >= order.world_floor),
    )


def _style_order(order: ShelfOrder) -> _Order:
    """``domain.library.shelf_sort_key`` as SQL."""
    return (case((_own(order), 0), else_=1), STATION.c.votes.desc(), STATION.c.id)


_COUNTRY_ORDER: Final[_Order] = (STATION.c.votes.desc(), STATION.c.id)
"""A country shelf holds one country, so the house-first part of the style order has nothing to sort."""


def _active_counts(connection: Connection) -> tuple[tuple[str, int], ...]:
    """How many active stations each country has: one row per country, so at most a few hundred."""
    counts = connection.execute(
        select(STATION.c.country, func.count()).where(active_station()).group_by(STATION.c.country)
    ).all()
    return tuple((str(country), int(count)) for country, count in counts)


@dataclass(frozen=True, slots=True, kw_only=True)
class _CountriesNumbered:
    """What numbering the countries did: the numbers given now, and the house countries left without one."""

    new: tuple[CountryNumber, ...]
    house_countries_without_number: tuple[str, ...]


def _number_the_countries(
    connection: Connection, *, counts: tuple[tuple[str, int], ...], order: ShelfOrder
) -> _CountriesNumbered:
    given = {str(country): str(number) for country, number in connection.execute(select(COUNTRY_NUMBER)).all()}
    numbered = country_numbering(counts, house_countries=order.house_countries, given=given)
    new = sorted(
        (CountryNumber(country=country, key=key) for country, key in numbered.items() if country not in given),
        key=lambda one: one.key,
    )
    if new:
        connection.execute(insert(COUNTRY_NUMBER), [{"country": one.country, "number": one.key} for one in new])
    return _CountriesNumbered(
        new=tuple(new),
        house_countries_without_number=house_countries_without_number(numbered, house_countries=order.house_countries),
    )


def _append_ranks(  # noqa: PLR0913 - one INSERT ... SELECT, every part of it named by the caller
    connection: Connection,
    *,
    kind: ShelfKind,
    key: ColumnElement[str],
    stations: FromClause,
    eligible: ColumnElement[bool],
    ordered_by: _Order,
    given_at: str,
) -> int:
    """Give every eligible active station without a number on its shelf the next ranks there, in shelf order."""
    highest = (
        select(LIBRARY_NUMBER.c.shelf_key, func.max(LIBRARY_NUMBER.c.rank_index).label("highest"))
        .where(LIBRARY_NUMBER.c.shelf_kind == kind.value)
        .group_by(LIBRARY_NUMBER.c.shelf_key)
        .subquery()
    )
    numbered = select(LIBRARY_NUMBER.c.station).where(
        LIBRARY_NUMBER.c.shelf_kind == kind.value,
        LIBRARY_NUMBER.c.shelf_key == key,
        LIBRARY_NUMBER.c.station == STATION.c.id,
    )
    rank = func.coalesce(highest.c.highest, SHORT_RANKS) + func.row_number().over(partition_by=key, order_by=ordered_by)
    chosen = (
        select(literal(kind.value), key, rank, STATION.c.id, literal(given_at))
        .select_from(stations.outerjoin(highest, highest.c.shelf_key == key))
        .where(active_station(), eligible, ~numbered.exists())
    )
    before = _numbers_on(connection, kind)
    connection.execute(insert(LIBRARY_NUMBER).from_select(list(_NUMBER_COLUMNS), chosen))
    # Counted, not read off rowcount: psycopg reports -1 for this INSERT ... SELECT through
    # SQLAlchemy (measured with SQLAlchemy 2.1.10 and psycopg 3.3.9), where SQLite reports the rows.
    return _numbers_on(connection, kind) - before


def _numbers_on(connection: Connection, kind: ShelfKind) -> int:
    counted = select(func.count()).select_from(LIBRARY_NUMBER).where(LIBRARY_NUMBER.c.shelf_kind == kind.value)
    return int(connection.execute(counted).scalar_one())


def _number_the_style_shelves(connection: Connection, *, order: ShelfOrder, given_at: str) -> int:
    return _append_ranks(
        connection,
        kind=ShelfKind.STYLE,
        key=STATION_STYLE.c.slot,
        stations=STATION_STYLE.join(STATION, STATION.c.id == STATION_STYLE.c.station),
        eligible=on_a_style_shelf(order),
        ordered_by=_style_order(order),
        given_at=given_at,
    )


def _number_the_country_shelves(connection: Connection, *, order: ShelfOrder, given_at: str) -> int:
    return _append_ranks(
        connection,
        kind=ShelfKind.COUNTRY,
        key=COUNTRY_NUMBER.c.number,
        stations=STATION.join(COUNTRY_NUMBER, COUNTRY_NUMBER.c.country == STATION.c.country),
        eligible=STATION.c.votes >= order.country_floor,
        ordered_by=_COUNTRY_ORDER,
        given_at=given_at,
    )


def standing_on(shelf: Shelf, order: ShelfOrder) -> tuple[Standing, _Order]:
    """The active stations standing on ``shelf`` now with their rank there, unordered, and the shelf's order."""
    numbered = and_(
        LIBRARY_NUMBER.c.shelf_kind == shelf.kind.value,
        LIBRARY_NUMBER.c.shelf_key == shelf.key,
        LIBRARY_NUMBER.c.station == STATION.c.id,
    )
    columns = (*STATION.c, LIBRARY_NUMBER.c.rank_index)
    if shelf.kind is ShelfKind.STYLE:
        stations = STATION_STYLE.join(STATION, STATION.c.id == STATION_STYLE.c.station).join(LIBRARY_NUMBER, numbered)
        standing = (
            select(*columns)
            .select_from(stations)
            .where(STATION_STYLE.c.slot == shelf.key, active_station(), on_a_style_shelf(order))
        )
        return standing, _style_order(order)
    country = select(COUNTRY_NUMBER.c.country).where(COUNTRY_NUMBER.c.number == shelf.key).scalar_subquery()
    standing = (
        select(*columns)
        .select_from(STATION.join(LIBRARY_NUMBER, numbered))
        .where(STATION.c.country == country, active_station(), STATION.c.votes >= order.country_floor)
    )
    return standing, _COUNTRY_ORDER


def _members(shelf: Shelf, order: ShelfOrder) -> Standing:
    """The shelf's stations in the shelf's order."""
    standing, ordered_by = standing_on(shelf, order)
    return standing.order_by(*ordered_by)


def _position(connection: Connection, standing: Standing, ordered_by: _Order, station_id: str | None) -> int | None:
    """Where ``station_id`` stands in ``standing``, counting from 0; ``None`` when it does not stand there."""
    if station_id is None:
        return None
    placed = standing.add_columns(func.row_number().over(order_by=ordered_by).label("place")).subquery()
    found = connection.execute(select(placed.c.place).where(placed.c.id == station_id)).scalar_one_or_none()
    return None if found is None else int(found) - 1


def library_station(found: RowMapping) -> LibraryStation:
    """The station row ``found`` as the record every reader of the library hands on, its name printable."""
    station_id = str(found["id"])
    return LibraryStation(
        id=station_id,
        name=stored_station_name(str(found["name"]), station_id=station_id),
        url=str(found["url"]),
        country=str(found["country"]),
        status=StationStatus(str(found["status"])),
    )


def _pick(
    found: RowMapping, shelf: Shelf, *, dialled: str | None, why: PickReason, rank_index: int | None = None
) -> LibraryPick:
    """A pick of the row ``found``; its permanent number is its rank on ``shelf``, and ``dialled`` defaults to it."""
    permanent = library_number_text(shelf, int(found["rank_index"]) if rank_index is None else rank_index)
    return LibraryPick(
        dialled=dialled or permanent, shelf=shelf, station=library_station(found), permanent=permanent, why=why
    )
