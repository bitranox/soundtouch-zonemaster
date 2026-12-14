"""``library status`` and ``library show``: the station library, read from the command line.

Both open the database WITHOUT the writer lock, like ``switch``, so they answer while the service
runs; neither writes anything. The library is replaced only by the running service's daily update,
so there is no verb here that changes it.

``show`` answers with what a number plays NOW: a short rank names the shelf's current top six, so
its answer depends on the shelf order the configuration gives (``library.house_countries`` and the
two floors). That order is read through the same config layers the service reads.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import rich_click as click
from pydantic import BaseModel

from ....__init__conf__ import service_command
from ....application.errors import StoreError
from ....application.outcome import ExitCode, OptionsError
from ....domain.library import PickReason, StationStatus, is_library_number, is_stale
from ...config.errors import ConfigInputError
from .. import safe_console
from ..boundary import configured_settings, layered_shelf_order
from ..context import config_for, shared_of
from ..envelope import Envelope, report_failure, write_envelope
from ..typed_click import argument
from .store_cmd import open_store_or_exit

if TYPE_CHECKING:
    from ....domain.library import LibraryPick, LibraryStatus, ShelfOrder
    from ..context import Shared

__all__ = ["LibraryShowReport", "LibraryStatusReport", "LibraryStatusView", "PickView", "StationView", "cli_library"]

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
    """The station library: which one the house holds, and what a library number plays now."""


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

    A station's name and address come from the data repo, an outside boundary that keeps a name as
    radio-browser wrote it; written raw, an escape sequence in one would retitle or clear the
    terminal reading this line. The JSON envelope keeps the text as the library holds it, because
    a JSON reader is no terminal and the escaping is JSON's own.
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


def _write(
    shared: Shared, *, command: str, report: LibraryStatusReport | LibraryShowReport, ok: bool, human: str
) -> None:
    if shared.mode.machine:
        if isinstance(report, LibraryStatusReport):
            write_envelope(Envelope[LibraryStatusReport](ok=ok, command=command, data=report), mode=shared.mode)
        else:
            write_envelope(Envelope[LibraryShowReport](ok=ok, command=command, data=report), mode=shared.mode)
        return
    safe_console.echo(human)
