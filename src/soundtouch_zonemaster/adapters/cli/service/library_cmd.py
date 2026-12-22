"""``library status``, ``library show`` and ``library shelves``: the station library, read from the command line.

All three open the database WITHOUT the writer lock, like ``switch``, so they answer while the
service runs; none writes anything. The library is replaced only by the running service's daily update,
so there is no verb here that changes it.

``show`` answers with what a number plays NOW: a short rank names the shelf's current top six, so
its answer depends on the shelf order the configuration gives (``library.house_countries`` and the
two floors). That order is read through the same config layers the service reads, and so is the
one ``shelves`` counts stations by: which style sits on which style shelf and which country got which
country number is otherwise written only in the data repo's ``styles.json`` and one log line. What it lists
are shelves, not numbers to dial: ``211`` alone is the house's own channel 211, ``2111`` the first
station of shelf 211.
"""

import unicodedata
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

import rich_click as click
from pydantic import BaseModel

from ....__init__conf__ import service_command
from ....application.errors import StoreError
from ....application.outcome import ExitCode, OptionsError
from ....domain.library import PickReason, ShelfKind, StationStatus, is_library_number, is_stale
from ...config.errors import ConfigInputError
from .. import safe_console
from ..boundary import configured_settings, layered_shelf_order
from ..context import config_for, shared_of
from ..envelope import Envelope, report_failure, write_envelope
from ..typed_click import argument
from .store_cmd import open_store_or_exit

if TYPE_CHECKING:
    from ....domain.browse import ShelfSummary
    from ....domain.library import LibraryPick, LibraryStatus, ShelfOrder
    from ..context import Shared

__all__ = [
    "LibraryShelvesReport",
    "LibraryShowReport",
    "LibraryStatusReport",
    "LibraryStatusView",
    "PickView",
    "ShelfView",
    "StationView",
    "cli_library",
]

ShelfKindWord = Literal["style", "country"]
"""How a shelf's kind is named outside the program: the digit a number starts with is the wire value."""

_KIND_WORDS: dict[ShelfKind, ShelfKindWord] = {ShelfKind.STYLE: "style", ShelfKind.COUNTRY: "country"}

_SHORT_SHA = 7


class LibraryStatusView(BaseModel):
    """The library the house holds: the data repo's commit, when it was loaded, and how it went.

    ``stale`` is the service's own test at its start: the last LOAD was a day ago or more (or at a
    time that cannot be believed). It is the age of the load, not of the last check: a data repo
    with no new commit is asked daily and not loaded again, so a stale library is no sign by
    itself that an update failed; the service's log says what each daily update did.
    """

    sha: str
    loaded_at: str | None
    """The time as the store keeps it (ISO 8601); ``None`` when what it keeps is no time with a zone."""
    stations: int
    bad_lines: int
    seconds: float
    stale: bool


class LibraryStatusReport(BaseModel):
    """What ``library status`` reports; ``library`` is ``None`` before the first update."""

    database: str
    library: LibraryStatusView | None


class StationView(BaseModel):
    """One library station, as ``show`` names it."""

    id: str
    name: str
    url: str
    country: str
    status: StationStatus


class PickView(BaseModel):
    """What a number plays now, and why that station (``exact``, ``short``, ``off_shelf``, ``retired_to_top``)."""

    dialled: str
    shelf: str
    permanent: str
    why: PickReason
    station: StationView


class LibraryShowReport(BaseModel):
    """What ``library show`` reports; ``pick`` is ``None`` for a number that plays nothing now."""

    database: str
    number: str
    pick: PickView | None


class ShelfView(BaseModel):
    """One shelf: its number, a style's name or a country's code, and its station count.

    The number is where a library number starts and dials nothing of the library alone: a rank follows
    it (``2111`` is the first station of shelf ``211``), and ``211`` is the house's own channel 211.
    """

    number: str
    kind: ShelfKindWord
    name: str
    stations: int


class LibraryShelvesReport(BaseModel):
    """What ``library shelves`` reports: every named style shelf in slot order, one with no station
    included, then in number order every country shelf at least one station stands on. A country that
    has a number and no station at or over ``library.country_floor`` is left out and counted in
    ``countries_left_out``. Empty before the first update."""

    database: str
    shelves: list[ShelfView]
    countries_left_out: int


def _shelf_view(tile: ShelfSummary) -> ShelfView:
    return ShelfView(number=tile.number, kind=_KIND_WORDS[tile.shelf.kind], name=tile.name, stations=tile.stations)


def _status_view(status: LibraryStatus, *, now: datetime) -> LibraryStatusView:
    return LibraryStatusView(
        sha=status.sha,
        loaded_at=None if status.loaded_at is None else status.loaded_at.isoformat(),
        stations=status.stations,
        bad_lines=status.bad_lines,
        seconds=status.seconds,
        stale=is_stale(status.loaded_at, now=now),
    )


def _pick_view(pick: LibraryPick) -> PickView:
    station = pick.station
    return PickView(
        dialled=pick.dialled,
        shelf=f"{pick.shelf.kind.value}{pick.shelf.key}",
        permanent=pick.permanent,
        why=pick.why,
        station=StationView(
            id=station.id, name=station.name, url=station.url, country=station.country, status=station.status
        ),
    )


@click.group("library", context_settings={"help_option_names": ["-h", "--help"]})
def cli_library() -> None:
    """The station library: which one the house holds, its shelves, and what a library number plays now."""


@cli_library.command("status", context_settings={"help_option_names": ["-h", "--help"]})
@click.pass_context
def cli_library_status(ctx: click.Context) -> None:
    """The library the house holds; exit 1 before the service has loaded one."""
    shared = shared_of(ctx)
    command = f"{service_command} library status"
    store = open_store_or_exit(ctx, shared, exclusive=False, command=command)
    try:
        status = store.library_status()
        where = store.where
    except StoreError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
        return
    finally:
        store.close()
    view = None if status is None else _status_view(status, now=datetime.now(UTC))
    report = LibraryStatusReport(database=where, library=view)
    _write(shared, command=command, report=report, ok=report.library is not None, human=_status_line(report))
    if report.library is None:
        ctx.exit(ExitCode.REFUSED)


@cli_library.command("show", context_settings={"help_option_names": ["-h", "--help"]})
@argument("number")
@click.pass_context
def cli_library_show(ctx: click.Context, *, number: str) -> None:
    """The station a library number plays now; exit 1 when it plays none."""
    shared = shared_of(ctx)
    command = f"{service_command} library show"
    if not is_library_number(number):
        message = (
            f"refused: {number!r} is not a library number; one starts with 2 (a style) or 3 (a country), "
            "then a shelf key 11 to 66 and a rank"
        )
        report_failure(OptionsError(message, exit_code=ExitCode.ERROR), command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    order = _order_or_exit(ctx, shared, command=command)
    store = open_store_or_exit(ctx, shared, exclusive=False, command=command)
    try:
        pick = store.resolve_library(number, order=order)
        where = store.where
    except StoreError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
        return
    finally:
        store.close()
    report = LibraryShowReport(database=where, number=number, pick=None if pick is None else _pick_view(pick))
    _write(shared, command=command, report=report, ok=report.pick is not None, human=_show_line(report))
    if report.pick is None:
        ctx.exit(ExitCode.REFUSED)


@cli_library.command("shelves", context_settings={"help_option_names": ["-h", "--help"]})
@click.pass_context
def cli_library_shelves(ctx: click.Context) -> None:
    """The library's shelves, each with its station count; exit 1 before a library is loaded.

    Listed are every named style, also with no station on it, and every country with at least one
    station of library.country_floor votes or more. How many countries have a number and no such
    station is said, not which.

    Dial a shelf's number followed by a rank: 2111 is the first station of shelf 211.
    """
    shared = shared_of(ctx)
    command = f"{service_command} library shelves"
    order = _order_or_exit(ctx, shared, command=command)
    store = open_store_or_exit(ctx, shared, exclusive=False, command=command)
    try:
        tiles = store.library_shelves(order=order)
        left_out = store.countries_without_a_shelf(order=order)
        where = store.where
    except StoreError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
        return
    finally:
        store.close()
    report = LibraryShelvesReport(
        database=where, shelves=[_shelf_view(tile) for tile in tiles], countries_left_out=left_out
    )
    human = _shelves_table(report, country_floor=order.country_floor)
    _write(shared, command=command, report=report, ok=bool(report.shelves), human=human)
    if not report.shelves:
        ctx.exit(ExitCode.REFUSED)


def _order_or_exit(ctx: click.Context, shared: Shared, *, command: str) -> ShelfOrder:
    try:
        return layered_shelf_order(configured_settings(config_for(shared).config))
    except OptionsError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(exc.exit_code)
    except ConfigInputError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)


def _status_line(report: LibraryStatusReport) -> str:
    library = report.library
    if library is None:
        # True for any settle_s and for a first update that fails: no figure here can go stale.
        return (
            f"{report.database}: no library yet; the running service asks the data repo library.settle_s "
            "seconds after it starts, then once a day at its update minute, and keeps asking daily while an "
            "update fails"
        )
    line = (
        f"{report.database}: library at {library.sha[:_SHORT_SHA]}, {library.stations} stations, "
        f"{library.bad_lines} bad lines, loaded {library.loaded_at or 'at a time the database cannot say'}"
    )
    stale = ", stale (not loaded in the last day; a data repo without a new commit is not loaded again)"
    return f"{line}{stale}" if library.stale else line


def _shown(text: str) -> str:
    """``text`` for a terminal: every control character (Unicode ``Cc``, ESC among them) as ``\\xNN``.

    A style's name comes from the data repo, an outside boundary, as it was written there, and so does
    a station's address; written raw, an escape sequence in one would retitle or clear the terminal
    reading this line. A station's name arrives printable (``domain/library.stored_station_name``) and
    passes through unchanged. The JSON envelope keeps a style's name as the library holds it, the
    control characters as JSON escapes (``envelope.write_envelope``).
    """
    return "".join(
        f"\\x{ord(character):02x}" if unicodedata.category(character) == "Cc" else character for character in text
    )


def _show_line(report: LibraryShowReport) -> str:
    pick = report.pick
    if pick is None:
        return f"{report.database}: {report.number} plays nothing now"
    station = pick.station
    return (
        f"{report.database}: {pick.dialled} plays {_shown(station.name)} ({station.country}), "
        f"number {pick.permanent}, {pick.why}: {_shown(station.url)}"
    )


def _shelves_table(report: LibraryShelvesReport, *, country_floor: int) -> str:
    """One line naming the database and how a shelf is dialled, then a table: shelf number, kind,
    station count, name (escaped); then how many numbered countries the table leaves out, if any."""
    if not report.shelves:
        return f"{report.database}: no library yet, so no shelves"
    rows = [
        f"{shelf.number:<6}  {shelf.kind:<7}  {shelf.stations:>8}  {_shown(shelf.name)}" for shelf in report.shelves
    ]
    first = report.shelves[0].number
    dialled = f"dial a shelf's number and a rank, {first}1 for the first station of shelf {first}"
    heading = "shelf   kind     stations  name"
    if report.countries_left_out:
        left_out = (
            "1 more country has"
            if report.countries_left_out == 1
            else f"{report.countries_left_out} more countries have"
        )
        rows.append(f"{left_out} a number and no station of {country_floor} votes or more (library.country_floor)")
    return "\n".join([f"{report.database}: {len(report.shelves)} shelves; {dialled}", heading, *rows])


def _write(
    shared: Shared,
    *,
    command: str,
    report: LibraryStatusReport | LibraryShowReport | LibraryShelvesReport,
    ok: bool,
    human: str,
) -> None:
    if shared.mode.machine:
        if isinstance(report, LibraryStatusReport):
            write_envelope(Envelope[LibraryStatusReport](ok=ok, command=command, data=report), mode=shared.mode)
        elif isinstance(report, LibraryShowReport):
            write_envelope(Envelope[LibraryShowReport](ok=ok, command=command, data=report), mode=shared.mode)
        else:
            write_envelope(Envelope[LibraryShelvesReport](ok=ok, command=command, data=report), mode=shared.mode)
        return
    safe_console.echo(human)
