"""The station library's curator: one night of radio-browser, checked, merged and written into the data repo.

Run from this checkout's venv (the check uses the package's own frame parser and fetch):

    .venv/bin/python tools/curate_stations.py --json run --data-dir /path/to/stations-checkout

A night: read last night's ``stations/*.jsonl`` and ``styles.json`` (the seed
``tools/stations_styles.json`` on the very first night); page radio-browser in vote order down to
the country floor, the whole pass from one mirror into the night's spool, screening each row
(HLS, codec, votes, bitrate, country); then check each spooled candidate's stream,
``concurrency`` at a time; match the passes to style shelves; merge with last night
(``stations_spool``); weigh the safety stop; write the files. The check history records every
station's night; a station failing ``retire_after_nights`` nights in a row is retired. A check that
raises an error none of its rules foresees fails that one station as ``unexpected``, counted in the
envelope's ``check_failures`` and named, with the error's type, in one stderr line; the night goes on.

A written night into a data repo that has no README of its own (``README.md``, ``README``,
``readme.txt``, any case) also puts ``tools/stations_readme.md`` there as ``README.md``; one already
there, edited or not, is never replaced.

It writes files and nothing else: no commit, no push. The data directory must exist (a clone of
the data repo, or a fresh ``git init``); a missing one is refused rather than created.

Exit codes are the house's: 0 the night was written (or, with ``--dry-run``, would have been); 1 the
safety stop held it back - the night ran, so the envelope is ``ok`` with ``data.stopped`` true; no
file changed, the check history was still kept, since it records what was measured; 2 it could not
run (settings, styles.json, last night's data, the check history, radio-browser unreachable or
answering far fewer rows than last night's library holds, a wrong ``--accept-retirements``,
``--limit`` without ``--dry-run``, a ``--night`` after today (UTC) or before the newest night the
history holds, or another night still running) - nothing changed, the history included. The same
``--night`` again is a re-run of that night and replaces its history rows. The envelope is always
printed; ``--json-bare`` puts it on one line. Only exit 0 without ``--dry-run`` leaves a data
directory that may be committed, and ``publishable`` says so.

``--accept-retirements N`` lets an operator take one night past the safety stop, after reading its
``retiring`` count from a stopped night: it holds only when N is exactly the number the night
retires, so a night that went on to retire more is still refused.

A ``--dry-run`` night reports what the files would hold - ``active``, ``retired``, ``unmatched``,
``files``, ``countries`` and every shelf - counted over the same merged rows a written night
writes, through the same code with the file writes left out; the data directory and the history
stay as they were.

``--dry-run --limit N`` is a trial against the real source: it reads the whole source as a night
does and checks only the first N candidates. A limited night is never written, since the stations it
did not check would count as failing.

One night at a time: a night holds ``state_dir/curate.lock`` (``flock``) while it runs, and a
second one started meanwhile is refused (``AlreadyRunning``) rather than queued.
"""

from __future__ import annotations

import asyncio
import copy
import fcntl
import itertools
import sqlite3
import sys
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, cast

import rich_click as click
from _click import current_context, option, run_cli
from pydantic import BaseModel, ValidationError
from stations_check import DEFAULT_GUARD, AddressGuard, CheckResult, HostGate, check_all, check_stream, stream_client
from stations_history import History, open_history
from stations_model import Candidate, NightReason, VoteRewrite, match_styles, meets_bitrate, safety_stop
from stations_settings import CurateSettings, SettingsError, curate_settings, load
from stations_source import (
    Floors,
    Paging,
    RadioBrowser,
    SourceRow,
    SourceUnavailableError,
    discover_mirrors,
    radio_browser_client,
    screen,
)
from stations_spool import Leftovers, MergeCounts, Spool, SpoolError, Written, clear_leftovers, open_spool, stations_dir

from soundtouch_zonemaster.adapters.files.station_line import (
    StationRecord,
    StyleFormatError,
    StyleTable,
)
from soundtouch_zonemaster.domain.library import StationStatus

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence

__all__ = ["NightNetwork", "NightOptions", "NightReport", "load_styles", "main", "run_night"]

COMMAND = "curate_stations"
EXIT_OK, EXIT_STOPPED, EXIT_ERROR = 0, 1, 2
SEED_STYLES = Path(__file__).resolve().parent / "stations_styles.json"
SEED_README = Path(__file__).resolve().parent / "stations_readme.md"
"""The README a written night puts into a data repo that has none."""


class StylesError(ValueError):
    """``styles.json`` cannot be read as a style table."""


class NightRefusedError(Exception):
    """A night that will not run, named in the envelope by ``code`` (the operator's word), not by the class."""

    code: ClassVar[str] = "NightRefused"


class AlreadyRunningError(NightRefusedError):
    """Another night holds the state directory's lock."""

    code = "AlreadyRunning"


class LimitNeedsDryRunError(NightRefusedError):
    """``--limit`` without ``--dry-run``: a night that checked only part of the source must not write it."""

    code = "LimitNeedsDryRun"


class SourceTooSmallError(NightRefusedError):
    """radio-browser answered with no rows, or far fewer than last night's library holds."""

    code = "SourceTooSmall"


class RetirementsNotAcceptedError(NightRefusedError):
    """``--accept-retirements`` named another count than the night would retire."""

    code = "RetirementsNotAccepted"


class NightInFutureError(NightRefusedError):
    """``--night`` names a day after today (UTC): the history would count it, and prune by it, before it came."""

    code = "NightInFuture"


class NightBeforeHistoryError(NightRefusedError):
    """``--night`` names a day before the newest night the history holds: a late night would decide by later ones.

    The same night again is allowed: it replaces that night's rows.
    """

    code = "NightBeforeHistory"


class StylesMissingError(NightRefusedError):
    """The data directory holds stations but no ``styles.json``: the table was lost, not never written."""

    code = "StylesMissing"


class Shelf(BaseModel):
    """One style shelf in the report: its name, every active station on it, and those a house abroad sees."""

    name: str
    stations: int
    world: int


class NightReport(BaseModel):
    """Everything a night decided, counted. Every map is bounded: by reasons, styles or countries.

    ``filtered`` and ``check_failures`` are keyed by ``NightReason``, and ``merge`` is the merge's
    own counts; in JSON each is an object, as before.
    """

    night: date
    data_dir: str
    dry_run: bool
    written: bool
    publishable: bool
    """Whether the data directory now holds a night that may be committed: only a written one does."""
    stopped: bool
    styles_seeded: bool
    readme_written: bool
    """Whether this night put ``README.md`` into the data repo, which it does only when the repo has no README."""
    source_rows: int
    source_pages: int
    source_retries: int
    filtered: dict[NightReason, int]
    checked: int
    check_failures: dict[NightReason, int]
    passed: int
    merge: MergeCounts
    retiring: int
    active_before: int
    max_retire_fraction: float
    accepted_retirements: int | None
    """The count ``--accept-retirements`` named, when it took this night past the safety stop."""
    limit: int | None
    """The cap ``--limit`` put on the stream checks of this dry run; ``None`` checked every candidate."""
    active: int
    retired: int
    unmatched: int
    files: int
    countries: dict[str, int]
    shelves: dict[str, Shelf]
    elapsed_s: float
    """The night's wall time in seconds, lock to report: a ``--limit`` sample's time estimates a full night's."""


class Envelope(BaseModel):
    ok: bool
    command: str
    data: NightReport


class ErrorEnvelope(BaseModel):
    ok: bool = False
    command: str
    error: str
    message: str
    publishable: bool = False
    """A night that could not run left nothing to commit; said here too, so a caller reads one field."""


def _narrate(text: str) -> None:
    """Progress goes to stderr, so stdout carries the envelope and nothing else."""
    sys.stderr.write(f"{COMMAND}: {text}\n")


def load_styles(data_dir: Path, seed: Path) -> tuple[StyleTable, bool]:
    """The data repo's ``styles.json``, or the seed on the very first night; and whether it was the seed.

    The seed stands in only while ``stations/`` holds no file: once stations were written, a missing
    table was lost, and seeding it again could give the houses' shelf numbers to other styles.
    """
    target = data_dir / "styles.json"
    try:
        text, seeded = target.read_text(encoding="utf-8"), False
    except FileNotFoundError:
        folder = stations_dir(data_dir)
        if _holds_a_file(folder):
            message = f"{target} is missing while {folder} holds stations: restore it from the data repo"
            raise StylesMissingError(message) from None
        text, seeded = seed.read_text(encoding="utf-8"), True
    where = seed if seeded else target
    try:
        return StyleTable.model_validate_json(text), seeded
    except StyleFormatError as exc:
        message = f"{where}: {exc}"
        raise StylesError(message) from None
    except ValidationError as exc:
        message = f"{where}: not a style table ({exc.error_count()} errors, first: {exc.errors()[0]['msg']})"
        raise StylesError(message) from None


def _holds_a_file(folder: Path) -> bool:
    return folder.is_dir() and any(entry.is_file() for entry in folder.iterdir())


def _utc_today() -> date:
    return datetime.now(UTC).date()


@dataclass(frozen=True, slots=True)
class NightNetwork:
    """What a night reaches the world through, beside the settings: the network and the clock; a test gives its own."""

    guard: AddressGuard = DEFAULT_GUARD
    """How a stream check resolves a station and which addresses it may connect to."""
    pause: Callable[[float], Awaitable[None]] = asyncio.sleep
    """How the night waits before it asks radio-browser again."""
    discover: Callable[[], Awaitable[Sequence[str]]] = discover_mirrors
    """radio-browser's servers as DNS lists them; empty sends the night to the configured mirrors."""
    today: Callable[[], date] = _utc_today
    """Today's date in UTC: the night recorded when none is given, and the latest one a night may name."""


DEFAULT_NETWORK = NightNetwork()


@dataclass(frozen=True, slots=True)
class NightOptions:
    """What the operator asked of this one night, beside the settings every night shares."""

    night: date
    """The night the history records the checks under."""
    dry_run: bool = False
    """Check and count everything, write nothing, keep no history."""
    accept_retirements: int | None = None
    """Pass the safety stop when the night retires exactly this many stations; ``None`` keeps the stop."""
    limit: int | None = None
    """Check at most this many candidates (a trial run); allowed only with ``dry_run``."""


class _NightRun:
    """One night's working set: what it reads with, what it writes to, and what it has counted so far."""

    def __init__(self, settings: CurateSettings, styles: StyleTable, options: NightOptions) -> None:
        self.settings = settings
        self.styles = styles
        self.night = options.night
        self.limit = options.limit
        self.floors = Floors(
            country_floor=settings.country_floor,
            mp3_floor_kbps=settings.mp3_floor_kbps,
            aac_floor_kbps=settings.aac_floor_kbps,
        )
        self.rows = 0
        self.filtered: Counter[NightReason] = Counter()
        self.failures: Counter[NightReason] = Counter()
        self.checked = 0
        self.passed = 0
        self.pages: int = 0
        self.retries: int = 0

    async def read_source(self, spool: Spool, *, network: NightNetwork) -> None:
        """Every row of one whole pass over radio-browser into the spool, screened, each station once.

        Nothing is checked until the pass is complete: a pass that breaks is begun again on the next
        mirror, and what the broken one spooled and counted is thrown away with it (``restart``).
        """
        async with radio_browser_client() as client:
            mirrors = await _mirrors(self.settings, network)
            source = RadioBrowser(client, _paging(self.settings, mirrors), pause=network.pause)
            try:
                async for row in source.stations(
                    min_votes=self.settings.country_floor, on_restart=lambda: self.restart(spool)
                ):
                    self.rows += 1
                    if source.pages != self.pages:
                        self.pages = source.pages
                        _narrate(f"page {self.pages}: {self.rows} rows")
                    self.spool_row(row, spool)
            finally:
                self.pages, self.retries = source.pages, source.retries

    def spool_row(self, row: SourceRow, spool: Spool) -> None:
        """One row screened: counted as filtered or a repeat, or spooled as a candidate for the check.

        A parsed row the screen drops is still a station radio-browser lists: it is marked seen with the
        screen's reason, so the history says why it was not checked rather than that it was not offered.
        A malformed row has no id to mark.
        """
        if row is NightReason.MALFORMED:
            self.filtered[row] += 1
            return
        verdict = screen(row, self.floors)
        if isinstance(verdict, NightReason):
            self.filtered[verdict] += 1
            station = row.stationuuid.strip()  # the id a candidate would carry, so it meets last night's line
            if spool.first_sight(station):
                spool.add_filtered(station, verdict)
        elif not spool.first_sight(verdict.id):
            self.filtered[NightReason.REPEAT] += 1
        else:
            spool.add_candidate(verdict)

    def restart(self, spool: Spool) -> None:
        """A pass broke: forget its rows, so the next mirror's pass is counted and spooled from nothing."""
        _narrate(f"the pass broke after {self.rows} rows; reading it again from the next mirror")
        self.rows = 0
        self.filtered.clear()
        spool.forget_source()

    def take(self, candidate: Candidate, result: CheckResult, *, history: History, spool: Spool) -> None:
        """One check's verdict into the history and, when the station plays and clears its floor, the ledger."""
        self.checked += 1
        reason = result.reason
        if (
            result.ok
            and result.codec is not None
            and not meets_bitrate(
                result.codec,
                candidate.bitrate,
                mp3_floor_kbps=self.settings.mp3_floor_kbps,
                aac_floor_kbps=self.settings.aac_floor_kbps,
            )
        ):
            reason = NightReason.BITRATE  # radio-browser named another codec than the stream holds
        history.record(candidate.id, self.night, reason)
        if reason is not NightReason.OK:
            self.failures[reason] += 1
            return
        self.passed += 1
        spool.add_passed(_record_of(candidate, result, self.styles))

    async def check_spooled(self, history: History, spool: Spool, *, network: NightNetwork) -> None:
        """Every spooled candidate's stream, checked ``concurrency`` at a time, ``per_host`` per host.

        A check that raises an ordinary exception no rule of the check foresees fails that one station
        as ``unexpected`` and the night goes on; a cancel, an interrupt or an exit still ends the night.
        """
        settings = self.settings
        async with stream_client(concurrency=settings.concurrency, guard=network.guard) as client:
            hosts = HostGate(per_host=settings.per_host)

            async def check(candidate: Candidate) -> CheckResult:
                try:
                    async with hosts.hold(candidate.url):
                        return await check_stream(
                            client, candidate.url, read_bytes=settings.read_bytes, timeout_s=settings.timeout_s
                        )
                except Exception as exc:  # noqa: BLE001 - one station's check never ends the night; the log names it
                    return _unexpected(candidate, exc)

            spooled = _spooled(spool, limit=self.limit)
            async for candidate, result in check_all(spooled, check, concurrency=settings.concurrency):
                self.take(candidate, result, history=history, spool=spool)
                if self.checked % settings.page_size == 0:
                    _narrate(f"{self.checked} checked, {self.passed} passed")

    def report(self, outcome: _Outcome, *, elapsed_s: float) -> NightReport:
        """The envelope's data: this run's counters, what the merge and the write decided, and how long it took."""
        library = outcome.library or Written()
        counts = outcome.counts
        return NightReport(
            night=self.night,
            data_dir=self.settings.data_dir,
            dry_run=outcome.dry_run,
            written=outcome.written,
            publishable=outcome.written,
            stopped=outcome.stopped,
            styles_seeded=outcome.seeded,
            readme_written=outcome.readme_written,
            source_rows=self.rows,
            source_pages=self.pages,
            source_retries=self.retries,
            filtered=dict(self.filtered),
            checked=self.checked,
            check_failures=dict(self.failures),
            passed=self.passed,
            merge=counts,
            retiring=counts.retiring,
            active_before=counts.active_before,
            max_retire_fraction=self.settings.max_retire_fraction,
            accepted_retirements=outcome.accepted,
            limit=self.limit,
            active=library.active,
            retired=library.retired,
            unmatched=library.unmatched,
            files=library.files,
            countries=dict(sorted(library.countries.items())),
            shelves={
                slot: Shelf(name=style.name, stations=library.styles[slot], world=library.world_styles[slot])
                for slot, style in self.styles.filled()
            },
            elapsed_s=round(elapsed_s, 3),
        )


@dataclass(slots=True)
class _Outcome:
    """What the end of the night decided."""

    dry_run: bool
    seeded: bool
    accepted: int | None = None
    stopped: bool = False
    counts: MergeCounts = field(default_factory=MergeCounts)
    library: Written | None = None
    """What the files hold after the night: written, or counted the same way by a dry run; None when stopped."""
    written: bool = False
    readme_written: bool = False


_UNEXPECTED_TEXT = 200
"""How much of an unforeseen error's message the log line carries: the message can hold a peer's bytes."""


def _type_name(exc: BaseException) -> str:
    """The exception's class as it is imported: the bare name for a builtin one."""
    kind = type(exc)
    return kind.__qualname__ if kind.__module__ == "builtins" else f"{kind.__module__}.{kind.__qualname__}"


def _unexpected(candidate: Candidate, exc: Exception) -> CheckResult:
    """A check that raised what no rule of it foresees: one log line naming the station and the error's type.

    A group's line also names the types it holds, each once: the cause is one of them. The message
    is cut and written as a Python literal, since a station's server may have put any bytes into it.
    """
    name, text = _type_name(exc), str(exc)[:_UNEXPECTED_TEXT]
    if isinstance(exc, ExceptionGroup):
        # The narrowed group's member type is unknown to the checker; an ExceptionGroup holds Exceptions.
        group = cast("ExceptionGroup[Exception]", exc)
        held = dict.fromkeys(_type_name(inner) for inner in group.exceptions)
        name = f"{name} of {', '.join(held)}"
    _narrate(f"station {candidate.id}: the check raised {name} {text!r}; counted as unexpected")
    return CheckResult(ok=False, codec=None, reason=NightReason.UNEXPECTED)


async def _spooled(spool: Spool, *, limit: int | None) -> AsyncGenerator[Candidate]:
    """The spooled candidates as the checker takes them: one at a time, when a check slot frees, at most ``limit``."""
    for candidate in itertools.islice(spool.candidates(), limit):
        yield candidate


def _record_of(candidate: Candidate, result: CheckResult, styles: StyleTable) -> StationRecord:
    return StationRecord(
        id=candidate.id,
        name=candidate.name,
        url=candidate.url,
        codec=result.codec or candidate.claimed_codec,
        bitrate=candidate.bitrate,
        country=candidate.country,
        styles=match_styles(candidate.tags, candidate.name, styles),
        votes=candidate.votes,
        homepage=candidate.homepage,
        favicon=candidate.favicon,
        status=StationStatus.ACTIVE,
        retired_at=None,
    )


async def _mirrors(settings: CurateSettings, network: NightNetwork) -> tuple[str, ...]:
    """The servers DNS lists tonight, else the configured mirrors; bounded by one page's time."""
    try:
        async with asyncio.timeout(settings.page_timeout_s):
            found = tuple(await network.discover())
    except (TimeoutError, OSError) as exc:
        _narrate(f"radio-browser server discovery failed ({type(exc).__name__}); using the configured mirrors")
        return settings.mirrors
    if not found:
        _narrate("DNS lists no radio-browser server; using the configured mirrors")
        return settings.mirrors
    _narrate(f"radio-browser servers from DNS: {', '.join(found)}")
    return found


def _paging(settings: CurateSettings, mirrors: tuple[str, ...]) -> Paging:
    return Paging(
        mirrors=mirrors,
        page_size=settings.page_size,
        attempts=settings.attempts,
        retry_pause_s=settings.retry_pause_s,
        page_timeout_s=settings.page_timeout_s,
        max_pages=settings.max_pages,
    )


def _finish(run: _NightRun, history: History, spool: Spool, outcome: _Outcome, *, seed: Path) -> None:
    """Merge, weigh the safety stop, write (or for a dry run count) unless stopped, and keep the history unless dry."""
    settings, night = run.settings, run.night
    data_dir = Path(settings.data_dir).expanduser()
    for station in spool.previous_not_seen():
        history.record(station, night, NightReason.NOT_IN_SOURCE)
    for station, reason in spool.previous_filtered():
        history.record(station, night, reason)
    outcome.counts = spool.merge(
        night,
        retire_due=lambda station: history.retire_due(station, nights=settings.retire_after_nights),
        votes=VoteRewrite(
            world_floor=settings.world_floor,
            country_floor=settings.country_floor,
            min_percent=settings.vote_move_percent,
            min_votes=settings.vote_move_votes,
        ),
    )
    outcome.stopped = _stopped(outcome, max_fraction=settings.max_retire_fraction)
    if outcome.stopped:
        pass
    elif outcome.dry_run:
        outcome.library = spool.count(world_floor=settings.world_floor)
    else:
        styles = seed.read_bytes() if outcome.seeded else None
        readme = None if _has_readme(data_dir) else SEED_README.read_bytes()
        outcome.library = spool.write(data_dir, world_floor=settings.world_floor, styles=styles, readme=readme)
        outcome.written = True
        outcome.readme_written = readme is not None
    history.prune(before=night - timedelta(days=settings.history_days))
    if not outcome.dry_run:
        history.commit()


def _has_readme(data_dir: Path) -> bool:
    """Whether the data repo has a README of its own, whatever its extension or case: one there is never replaced."""
    return any(entry.stem.casefold() == "readme" for entry in data_dir.iterdir())


def _stopped(outcome: _Outcome, *, max_fraction: float) -> bool:
    """Whether the safety stop holds the night back; a count the operator accepted must be exactly tonight's."""
    retiring = outcome.counts.retiring
    if outcome.accepted is None:
        return safety_stop(retiring=retiring, active_before=outcome.counts.active_before, max_fraction=max_fraction)
    if outcome.accepted != retiring:
        message = f"the night would retire {retiring}, not {outcome.accepted}: nothing was written or kept"
        raise RetirementsNotAcceptedError(message)
    return False


def _require_enough_source(run: _NightRun, spool: Spool) -> None:
    """Refuse a night whose source is empty or far below last night's library, before anything is checked."""
    active_before = spool.active_before()
    if run.rows == 0 or run.rows < run.settings.min_source_fraction * active_before:
        message = (
            f"radio-browser returned {run.rows} rows where last night's library held {active_before} active "
            f"stations (at least {run.settings.min_source_fraction:g} of them are needed): nothing was checked"
        )
        raise SourceTooSmallError(message)


def _narrate_leftovers(leftovers: Leftovers, data_dir: Path) -> None:
    """Say what a killed night had left in the data directory; a night that ended normally left nothing to say."""
    if leftovers.restored:
        _narrate(f"a night was killed while it swapped {data_dir}/stations in: last night's stations/ is back in place")
    if leftovers.removed:
        _narrate(f"removed {leftovers.removed} leftover(s) of a killed night in {data_dir}")


@contextmanager
def _night_lock(state_dir: Path) -> Generator[None]:
    """The state directory to this night alone, for as long as it runs; a second night is refused, not queued.

    flock, so the lock goes with the process: a night that is killed leaves no lock behind to clear.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "curate.lock"
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            message = f"another night is running: it holds {path}"
            raise AlreadyRunningError(message) from None
        yield


async def run_night(
    settings: CurateSettings,
    options: NightOptions,
    *,
    seed: Path = SEED_STYLES,
    network: NightNetwork = DEFAULT_NETWORK,
) -> NightReport:
    """One night, start to finish. Raises before anything is kept when radio-browser, the data or the styles fail."""
    if options.limit is not None and not options.dry_run:
        message = f"--limit {options.limit} checks only part of the source, so it needs --dry-run"
        raise LimitNeedsDryRunError(message)
    if not settings.data_dir:
        message = "no data directory: give --data-dir or set curate.data_dir"
        raise SettingsError(message)
    data_dir = Path(settings.data_dir).expanduser()
    if not data_dir.is_dir():
        # A mistyped path must not answer with a fresh empty library: the data repo is cloned first.
        message = f"data directory {data_dir} does not exist: clone the data repo there first"
        raise SettingsError(message)
    today = network.today()
    if options.night > today:
        message = f"--night {options.night.isoformat()} is after today ({today.isoformat()}, UTC)"
        raise NightInFutureError(message)
    state_dir = Path(settings.state_dir).expanduser()
    with _night_lock(state_dir), open_history(state_dir / "history.sqlite") as history:
        newest = history.newest_night()
        if newest is not None and options.night < newest:
            message = (
                f"--night {options.night.isoformat()} is before {newest.isoformat()}, "
                "the newest night the history holds"
            )
            raise NightBeforeHistoryError(message)
        started = time.monotonic()
        _narrate_leftovers(clear_leftovers(data_dir), data_dir)
        styles, seeded = load_styles(data_dir, seed)
        run = _NightRun(settings, styles, options)
        outcome = _Outcome(dry_run=options.dry_run, seeded=seeded, accepted=options.accept_retirements)
        with open_spool(state_dir / "night.sqlite") as spool:
            spool.load_previous(data_dir)
            await run.read_source(spool, network=network)
            _require_enough_source(run, spool)
            await run.check_spooled(history, spool, network=network)
            _finish(run, history, spool, outcome, seed=seed)
    return run.report(outcome, elapsed_s=time.monotonic() - started)


_REFUSALS = (
    SettingsError,
    StylesError,
    SpoolError,
    SourceUnavailableError,
    NightRefusedError,
    OSError,
    sqlite3.Error,
)
"""Everything a night can meet that must end in the envelope rather than a traceback."""


def _indent() -> int | None:
    return None if bool(current_context().find_root().params.get("as_json_bare")) else 2


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@option("--json-bare", "as_json_bare", is_flag=True, help="as --json, on one line for jq")
@option("--json", "as_json", is_flag=True, help="the envelope indented (it is always printed)")
def cli(*, as_json: bool, as_json_bare: bool) -> None:
    """Curate the station library from radio-browser into a data repo checkout. Always prints JSON."""
    del as_json, as_json_bare  # read by _indent from the root context


@cli.command("run")
@option("--data-dir", "data_dir", default=None, help="the data repo checkout to write (else curate.data_dir)")
@option("--state-dir", "state_dir", default=None, help="where the check history lives (else curate.state_dir)")
@option("--concurrency", "concurrency", type=int, default=None, help="stream checks at once (else curate.concurrency)")
@option(
    "--night",
    "night",
    default=None,
    help="the night to record, YYYY-MM-DD (default: today, UTC); not after today, not before the newest night recorded",
)
@option("--dry-run", "dry_run", is_flag=True, help="check and count everything, write nothing, keep no history")
@option(
    "--accept-retirements",
    "accept_retirements",
    type=click.IntRange(min=0),
    default=None,
    help="pass the safety stop for this night only, when it retires exactly this many stations",
)
@option(
    "--limit",
    "limit",
    type=click.IntRange(min=1),
    default=None,
    help="check at most this many candidates (a trial; only with --dry-run)",
)
def cli_run(  # noqa: PLR0913 - a click callback's signature IS the option list; the only shorter form is an untyped **kwargs
    *,
    data_dir: str | None,
    state_dir: str | None,
    concurrency: int | None,
    night: str | None,
    dry_run: bool,
    accept_retirements: int | None,
    limit: int | None,
) -> None:
    """One night: read radio-browser, check every candidate, write stations/<cc>.jsonl."""
    ctx = current_context()
    command = f"{COMMAND} run"
    try:
        when = date.fromisoformat(night) if night else _network(ctx).today()
        settings = curate_settings(load(), data_dir=data_dir, state_dir=state_dir, concurrency=concurrency)
        options = NightOptions(night=when, dry_run=dry_run, accept_retirements=accept_retirements, limit=limit)
        report = asyncio.run(run_night(settings, options, network=_network(ctx)))
    except (*_REFUSALS, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        name = exc.code if isinstance(exc, NightRefusedError) else type(exc).__name__
        refusal = ErrorEnvelope(command=command, error=name, message=str(exc))
        sys.stdout.write(refusal.model_dump_json(indent=_indent()) + "\n")
        ctx.exit(EXIT_ERROR)
    # A stopped night ran and its answer is no: ok, with data.stopped, and exit 1.
    sys.stdout.write(Envelope(ok=True, command=command, data=report).model_dump_json(indent=_indent()) + "\n")
    ctx.exit(EXIT_STOPPED if report.stopped else EXIT_OK)


def _network(ctx: click.Context) -> NightNetwork:
    """The network ``main`` was handed, carried on the root context."""
    given = ctx.find_root().obj
    return given if isinstance(given, NightNetwork) else DEFAULT_NETWORK


def main(argv: Sequence[str] | None = None, *, network: NightNetwork = DEFAULT_NETWORK) -> int:
    """The command, run against ``network`` (a test hands its own; a host runs the default)."""
    command = copy.copy(cli)
    command.context_settings = {**cli.context_settings, "obj": network}
    return run_cli(command, argv=argv, prog_name=COMMAND)


if __name__ == "__main__":
    sys.exit(main())
