"""One night's ledger: last night's stations, tonight's passes, the merge, and the files written from it.

A night handles tens of thousands of stations, and every stage takes them one at a time (the
design's memory rule): last night's ``stations/*.jsonl`` is read line by line into a throwaway
SQLite file, each station that passes tonight goes in as it passes, and the files are written back
out of it in ``stationuuid`` order. What Python holds at any moment is one station, one group of
copies of one programme, and counters bounded by the number of styles and countries.

The merge applies three rules, in this order:

1. Copies of one programme (same country, same ``dedupe_key``) that passed tonight: the better one
   stays (``keep_better``). A loser that was in the library before is RETIRED, so its number is
   never reused; a loser that is new tonight is simply not added. A better copy that is still
   active but failed tonight (and is not due for retirement) counts as well: tonight's best of the
   others is then not added, or stays retired, until that better copy is itself retired.
2. A station that passed tonight and that rule 1 keeps is active, whatever it was before; a copy
   rule 1 holds back behind a better copy that failed tonight stays retired, or is not added. A
   kept station keeps last night's line byte for byte unless a field the house acts on changed
   (everything but ``votes``) or its votes made a big move (``VoteRewrite``: across
   ``world_floor`` or ``country_floor``, or by 25 percent and 10 votes of the line's own by
   default). Votes drift every night, and a line rewritten for every
   drift would make each night's diff the whole library; a line never rewritten for them would keep
   a station off the world shelves its votes have earned.
3. A station from before that did not pass tonight keeps its line unchanged, until the history says
   it has failed enough nights in a row; then an active one is retired tonight.

"Its line" is the file's own bytes, not a re-serialisation of the parsed record.

No line ever leaves the data repo: a station is active or retired, and both keep their number.

The files are written into a staging directory inside the data directory (``STAGING``), and only
once every one of them is complete is the whole ``stations/`` directory swapped for the staged one:
the staged directory is renamed to ``stations.new``, the live one to ``stations.old``,
``stations.new`` to ``stations``, and ``stations.old`` is removed. A write that fails anywhere puts
last night's ``stations/`` back before the error leaves it. A run KILLED meanwhile cannot, so the
next night settles what it left (``clear_leftovers``) before it reads anything: a ``stations.old``
without a ``stations/`` is put back, and the staging directory, a ``stations.new`` and a
``stations.old`` beside a complete ``stations/`` are removed.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Self, TextIO

from stations_model import Candidate, NightReason, VoteRewrite, dedupe_key, keep_better, on_world_shelves

from soundtouch_zonemaster.adapters.files.station_line import StationRecord
from soundtouch_zonemaster.domain.library import StationStatus

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from datetime import date
    from pathlib import Path

__all__ = [
    "README_FILE",
    "STAGING",
    "Leftovers",
    "MergeCounts",
    "SpoolError",
    "Written",
    "clear_leftovers",
    "open_spool",
    "stations_dir",
]

STAGING = ".curate-staging"
"""The directory inside the data directory a night's files are written into before they are renamed in."""
STYLES_FILE = "styles.json"
README_FILE = "README.md"
_INCOMING = "stations.new"
"""The staged ``stations/`` moved beside the live one, the first step of the swap."""
_OUTGOING = "stations.old"
"""Last night's ``stations/`` moved aside, removed once the new one is in place."""

_SCHEMA = """
CREATE TABLE previous (
    id TEXT PRIMARY KEY, status TEXT NOT NULL, country TEXT NOT NULL, copies TEXT NOT NULL, line TEXT NOT NULL
);
CREATE INDEX previous_copies ON previous (country, copies);
CREATE TABLE seen (id TEXT PRIMARY KEY);
CREATE TABLE filtered (id TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE source (seq INTEGER PRIMARY KEY, line TEXT NOT NULL);
CREATE TABLE tonight (id TEXT PRIMARY KEY, country TEXT NOT NULL, copies TEXT NOT NULL, line TEXT NOT NULL);
CREATE TABLE result (id TEXT PRIMARY KEY, country TEXT NOT NULL, line TEXT NOT NULL);
CREATE TABLE carried (id TEXT PRIMARY KEY, country TEXT NOT NULL, line TEXT NOT NULL);
"""
# Two result tables because SQLite leaves undefined what a running SELECT sees of rows its own
# connection inserts meanwhile: the pass over last night's stations reads ``result`` to skip what
# tonight's passes already decided, so what it decides goes into ``carried`` instead.


class SpoolError(ValueError):
    """Last night's data cannot be read back as the curator wrote it."""


def stations_dir(data_dir: Path) -> Path:
    """Where the per-country files live inside the data repo."""
    return data_dir / "stations"


@dataclass(frozen=True, slots=True)
class Leftovers:
    """What a killed run had left in the data directory, and what was done with it."""

    removed: int = 0
    """Directories and half-written files removed."""
    restored: bool = False
    """Whether last night's ``stations/`` had been moved aside with no new one in its place, and was put back."""


def clear_leftovers(data_dir: Path) -> Leftovers:
    """Settle what a killed run left in the data directory: a swap cut short, its staging directory, half files.

    A run that ended normally leaves nothing, and this answers ``Leftovers()``.
    """
    swap = _settle_swap(data_dir)
    removed = swap.removed
    staging = data_dir / STAGING
    if staging.exists():
        shutil.rmtree(staging)
        removed += 1
    folder = stations_dir(data_dir)
    if folder.is_dir():
        for half in folder.glob(".*.tmp"):
            half.unlink()
            removed += 1
    return Leftovers(removed=removed, restored=swap.restored)


def _settle_swap(data_dir: Path) -> Leftovers:
    """Undo a swap cut short before the new ``stations/`` was in place, or finish one cut short after it."""
    live, incoming, outgoing = stations_dir(data_dir), data_dir / _INCOMING, data_dir / _OUTGOING
    restored = outgoing.is_dir() and not live.exists()
    if restored:
        outgoing.rename(live)
    removed = 0
    for leftover in (incoming, outgoing):
        if leftover.exists():
            shutil.rmtree(leftover)
            removed += 1
    return Leftovers(removed=removed, restored=restored)


@dataclass(slots=True)
class MergeCounts:
    """What the merge decided, counted as it went."""

    active_before: int = 0
    new: int = 0
    passed_again: int = 0
    reactivated: int = 0
    kept_failing: int = 0
    retired_failing: int = 0
    retired_duplicate: int = 0
    duplicates_dropped: int = 0
    still_retired: int = 0

    @property
    def retiring(self) -> int:
        """Stations active before tonight that tonight retires: what the safety stop weighs."""
        return self.retired_failing + self.retired_duplicate


@dataclass(slots=True)
class Written:
    """What the files hold after a write: per country, per style shelf, and stations no style took.

    ``styles`` counts every active station on a shelf; ``world_styles`` only those with the votes to
    stand on it outside their own country, which is the shelf a house abroad sees.
    """

    active: int = 0
    retired: int = 0
    unmatched: int = 0
    countries: Counter[str] = field(default_factory=Counter[str])
    styles: Counter[str] = field(default_factory=Counter[str])
    world_styles: Counter[str] = field(default_factory=Counter[str])
    files: int = 0


class Spool:
    """The ledger of one night, in a SQLite file that is deleted when the night is over."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def load_previous(self, data_dir: Path) -> int:
        """Read every line of last night's ``stations/*.jsonl``; how many stations there were."""
        loaded = 0
        for path in sorted(stations_dir(data_dir).glob("*.jsonl")):
            # newline="" keeps a line's own ending, so a kept line is written back as it was read.
            with path.open(encoding="utf-8", newline="") as lines:
                for number, line in enumerate(lines, start=1):
                    record = _parse(line, where=f"{path.name}:{number}")
                    self._db.execute(
                        "INSERT INTO previous (id, status, country, copies, line) VALUES (?, ?, ?, ?, ?)",
                        (record.id, record.status.value, record.country, _copies(record), line.removesuffix("\n")),
                    )
                    loaded += 1
        return loaded

    def first_sight(self, station: str) -> bool:
        """True the first time a station id is offered tonight; radio-browser's paging can offer it twice."""
        cursor = self._db.execute("INSERT OR IGNORE INTO seen (id) VALUES (?)", (station,))
        return cursor.rowcount == 1

    def add_filtered(self, station: str, reason: NightReason) -> None:
        """A row radio-browser still lists but the screen drops: offered tonight, and why it was not checked.

        Call it only on the station's first sight, so the reason is the one its first row earned.
        """
        self._db.execute("INSERT INTO filtered (id, reason) VALUES (?, ?)", (station, reason.value))

    def previous_filtered(self) -> Iterator[tuple[str, NightReason]]:
        """Every station from before that radio-browser offered tonight but the screen dropped, with the reason."""
        rows = self._db.execute(
            "SELECT filtered.id, filtered.reason FROM filtered JOIN previous ON previous.id = filtered.id "
            "ORDER BY filtered.id"
        )
        for station, reason in rows:
            yield str(station), NightReason(str(reason))

    def add_candidate(self, candidate: Candidate) -> None:
        """A row that cleared the screen, kept until the whole source is read and its stream is checked."""
        self._db.execute("INSERT INTO source (line) VALUES (?)", (candidate.model_dump_json(),))

    def candidates(self) -> Iterator[Candidate]:
        """Tonight's candidates in the order radio-browser offered them, one at a time."""
        for (line,) in self._db.execute("SELECT line FROM source ORDER BY seq"):
            # Through json, not model_validate_json: pydantic's own JSON parser keeps every distinct
            # string it has seen, so a night of candidates would grow with the night.
            yield Candidate.model_validate(json.loads(str(line)))

    def forget_source(self) -> None:
        """Drop everything a source pass spooled, so a pass begun again on another mirror starts empty."""
        self._db.execute("DELETE FROM seen")
        self._db.execute("DELETE FROM filtered")
        self._db.execute("DELETE FROM source")

    def was_seen(self, station: str) -> bool:
        """Whether radio-browser offered this station tonight at all."""
        return self._db.execute("SELECT 1 FROM seen WHERE id = ?", (station,)).fetchone() is not None

    def add_passed(self, record: StationRecord) -> None:
        """A station that passed tonight's check, as it will be written unless a better copy beats it."""
        self._db.execute(
            "INSERT INTO tonight (id, country, copies, line) VALUES (?, ?, ?, ?)",
            (record.id, record.country, _copies(record), record.line()),
        )

    def previous_not_seen(self) -> Iterator[str]:
        """Every station from before that radio-browser did not offer tonight."""
        rows = self._db.execute("SELECT id FROM previous WHERE id NOT IN (SELECT id FROM seen) ORDER BY id")
        for (station,) in rows:
            yield str(station)

    def active_before(self) -> int:
        """How many of last night's stations were active."""
        return self._count("SELECT COUNT(*) FROM previous WHERE status = 'active'")

    def merge(self, night: date, *, retire_due: Callable[[str], bool], votes: VoteRewrite) -> MergeCounts:
        """Decide every station's line for tonight into the result table; nothing is written yet."""
        counts = MergeCounts()
        counts.active_before = self.active_before()
        self._merge_passed(night, counts, votes, retire_due)
        self._merge_previous(night, counts, retire_due)
        return counts

    def _merge_passed(
        self, night: date, counts: MergeCounts, votes: VoteRewrite, retire_due: Callable[[str], bool]
    ) -> None:
        for group in self._copy_groups():
            best = group[0]
            for record in group[1:]:
                best = keep_better(best, record)
            held_back = self._held_back(best, retire_due)
            for record in group:
                before = self._previous_status(record.id)
                if record is best and not held_back:
                    self._put_pass(record, votes)
                    _count_pass(counts, before)
                elif before is None:
                    counts.duplicates_dropped += 1
                elif before is StationStatus.ACTIVE:
                    self._put(_retired(self._previous_record(record.id), night))
                    counts.retired_duplicate += 1
                else:
                    self._put_line(record.id, record.country, self._previous_line(record.id))
                    counts.still_retired += 1

    def _held_back(self, best: StationRecord, retire_due: Callable[[str], bool]) -> bool:
        """Whether tonight's best copy stays out because a better copy is still active while it fails tonight.

        A copy beaten by another is retired so the library holds the better stream; the better one
        failing a night or two (still active, not yet due for retirement) must not hand the place
        back, or the beaten copy is active for exactly those nights and retired again on the next.
        No line records who beat whom, so the better copy is found as the station did: the same
        country and the same ``dedupe_key``, and ``keep_better``. A best that was active before is
        not held back: two copies both active are tonight's passes to settle, not this rule's.
        """
        if self._previous_status(best.id) is StationStatus.ACTIVE:
            return False
        rows = self._db.execute(
            "SELECT line FROM previous WHERE status = 'active' AND country = ? AND copies = ? "
            "AND id NOT IN (SELECT id FROM tonight)",
            (best.country, _copies(best)),
        )
        for (line,) in rows:
            other = StationRecord.model_validate_json(str(line))
            if not retire_due(other.id) and keep_better(best, other) is other:
                return True
        return False

    def _put_pass(self, record: StationRecord, votes: VoteRewrite) -> None:
        """A pass, as last night's own line unless a field the house acts on changed or its votes moved far."""
        line = self._previous_line(record.id) if self._previous_status(record.id) is not None else None
        if line is None:
            self._put(record)
            return
        before = _parse(line, where=record.id)
        if _acted_on(before) == _acted_on(record) and not votes.rewrites(before.votes, record.votes):
            self._put_line(record.id, record.country, line)
        else:
            # When the acted-on fields agree, tonight's record differs from the line only in its votes.
            self._put(record)

    def _merge_previous(self, night: date, counts: MergeCounts, retire_due: Callable[[str], bool]) -> None:
        rows = self._db.execute("SELECT line FROM previous WHERE id NOT IN (SELECT id FROM result) ORDER BY id")
        for (line,) in rows:
            record = StationRecord.model_validate_json(str(line))
            if record.status is StationStatus.RETIRED:
                counts.still_retired += 1
            elif retire_due(record.id):
                counts.retired_failing += 1
                self._put(_retired(record, night), table="carried")
                continue
            else:
                counts.kept_failing += 1
            self._put_line(record.id, record.country, str(line), table="carried")

    def write(
        self, data_dir: Path, *, world_floor: int, styles: bytes | None = None, readme: bytes | None = None
    ) -> Written:
        """Write the result into ``stations/<cc>.jsonl``, and ``styles`` and ``readme`` beside it when given.

        ``styles`` becomes ``styles.json`` and ``readme`` becomes ``README.md``, written as they are.

        One file per country, each in id order. Every file is written into the staging directory
        first; only when all of them are complete is the whole ``stations/`` swapped for the staged
        one, so a country file the result no longer names is gone with last night's directory. On
        any failure the staging directory is removed and last night's ``stations/`` is in place.
        """
        staging = data_dir / STAGING
        staged = stations_dir(staging)
        staged.mkdir(parents=True, exist_ok=True)
        try:
            with _CountryFiles(staged) as files:
                written = self._emit(files, world_floor=world_floor)
            for name, content in ((STYLES_FILE, styles), (README_FILE, readme)):
                if content is not None:
                    (staging / name).write_bytes(content)
            _rename_in(staging, data_dir)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return written

    def count(self, *, world_floor: int) -> Written:
        """What ``write`` would report for the result, counted on the same rows, with no file touched (a dry run)."""
        return self._emit(_CountryNames(), world_floor=world_floor)

    def _emit(self, sink: _CountryNames, *, world_floor: int) -> Written:
        """Hand every result line to ``sink`` in file order, one at a time, and count what the files then hold."""
        written = Written()
        rows = self._db.execute(
            "SELECT country, line FROM (SELECT id, country, line FROM result "
            "UNION ALL SELECT id, country, line FROM carried) ORDER BY country, id"
        )
        for country, line in rows:
            sink.add(str(country), str(line))
            _tally(written, StationRecord.model_validate_json(str(line)), world_floor=world_floor)
        written.files = len(sink.names)
        return written

    def _copy_groups(self) -> Iterator[list[StationRecord]]:
        """Tonight's passes, one group of copies of one programme at a time."""
        rows = self._db.execute("SELECT country, copies, line FROM tonight ORDER BY country, copies, id")
        group: list[StationRecord] = []
        key: tuple[str, str] | None = None
        for country, copies, line in rows:
            if (str(country), str(copies)) != key and group:
                yield group
                group = []
            key = (str(country), str(copies))
            group.append(StationRecord.model_validate_json(str(line)))
        if group:
            yield group

    def _put(self, record: StationRecord, *, table: str = "result") -> None:
        self._put_line(record.id, record.country, record.line(), table=table)

    def _put_line(self, station: str, country: str, line: str, *, table: str = "result") -> None:
        sql = f"INSERT INTO {table} (id, country, line) VALUES (?, ?, ?)"  # noqa: S608 - table is one of two literals
        self._db.execute(sql, (station, country, line))

    def _previous_status(self, station: str) -> StationStatus | None:
        row = self._db.execute("SELECT status FROM previous WHERE id = ?", (station,)).fetchone()
        return None if row is None else StationStatus(str(row[0]))

    def _previous_record(self, station: str) -> StationRecord:
        return StationRecord.model_validate_json(self._previous_line(station))

    def _previous_line(self, station: str) -> str:
        row = self._db.execute("SELECT line FROM previous WHERE id = ?", (station,)).fetchone()
        return str(row[0])

    def _count(self, sql: str) -> int:
        return int(self._db.execute(sql).fetchone()[0])


class _CountryNames:
    """The country files rows arriving grouped by country would fill, by name; a dry run's stand-in for the files."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    def add(self, country: str, line: str) -> None:
        """Note the file ``country`` goes into; ``line`` is taken as ``_CountryFiles`` takes it, and not kept."""
        self.names.add(_file_name(country))


class _CountryFiles(_CountryNames):
    """One open file at a time, for rows that arrive grouped by country; each renamed into place when done."""

    def __init__(self, target: Path) -> None:
        super().__init__()
        self._target = target
        self._out: TextIO | None = None
        self._country = ""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, *_rest: object) -> None:
        if exc_type is None:
            self._finish()
        elif self._out is not None:
            # A write that failed half way must not rename half a country over the whole one.
            self._out.close()
            self._temporary().unlink(missing_ok=True)

    def add(self, country: str, line: str) -> None:
        if self._out is None or country != self._country:
            self._finish()
            self._country = country
            self._out = self._temporary().open("w", encoding="utf-8", newline="\n")
            super().add(country, line)
        self._out.write(f"{line}\n")

    def _finish(self) -> None:
        if self._out is None:
            return
        self._out.close()
        self._out = None
        self._temporary().replace(self._target / _file_name(self._country))

    def _temporary(self) -> Path:
        return self._target / f".{_file_name(self._country)}.tmp"


def _rename_in(staging: Path, data_dir: Path) -> None:
    """Move a complete staged night into the data directory: the files beside ``stations/`` first, then the swap.

    ``styles.json`` goes in before the swap: a first night killed after its ``stations/`` is in place
    but before its table would leave stations without ``styles.json``, which the next night refuses.
    """
    for name in (STYLES_FILE, README_FILE):
        staged = staging / name
        if staged.exists():
            staged.replace(data_dir / name)
    _swap_in(stations_dir(staging), data_dir)


def _swap_in(staged: Path, data_dir: Path) -> None:
    """Replace the whole ``stations/`` with ``staged`` in three renames; any failure puts last night's back.

    The third rename is the moment tonight becomes the library. ``except BaseException`` because an
    interrupt between two renames must leave last night's directory in place just as an error does.
    """
    live, incoming, outgoing = stations_dir(data_dir), data_dir / _INCOMING, data_dir / _OUTGOING
    try:
        staged.rename(incoming)
        if live.exists():
            live.rename(outgoing)
        incoming.rename(live)
    except BaseException:
        _settle_swap(data_dir)
        raise
    shutil.rmtree(outgoing, ignore_errors=True)


def _file_name(country: str) -> str:
    """``at.jsonl`` for ``AT``: lowercase, so the name is one name on a case-insensitive filesystem too."""
    return f"{country.lower()}.jsonl"


def _parse(line: str, *, where: str) -> StationRecord:
    try:
        return StationRecord.model_validate_json(line)
    except ValueError as exc:
        message = f"{where}: not a station line ({exc.__class__.__name__})"
        raise SpoolError(message) from None


_NOT_ACTED_ON = frozenset({"votes"})
"""Fields a small change of which decides nothing for a house; ``VoteRewrite`` says when a big one does."""


def _acted_on(record: StationRecord) -> dict[str, object]:
    return record.model_dump(exclude=set(_NOT_ACTED_ON))


def _copies(record: StationRecord) -> str:
    """The key copies of one programme share within a country; a name of nothing but quality words shares none."""
    return dedupe_key(record.name) or record.id


def _retired(record: StationRecord, night: date) -> StationRecord:
    return StationRecord.model_validate(
        {**record.model_dump(), "status": StationStatus.RETIRED, "retired_at": night},
    )


def _count_pass(counts: MergeCounts, before: StationStatus | None) -> None:
    if before is None:
        counts.new += 1
    elif before is StationStatus.RETIRED:
        counts.reactivated += 1
    else:
        counts.passed_again += 1


def _tally(written: Written, record: StationRecord, *, world_floor: int) -> None:
    if record.status is StationStatus.RETIRED:
        written.retired += 1
        return
    written.active += 1
    written.countries[record.country] += 1
    if not record.styles:
        written.unmatched += 1
    world = on_world_shelves(record.votes, world_floor=world_floor)
    for slot in record.styles:
        written.styles[slot] += 1
        written.world_styles[slot] += int(world)


@contextmanager
def open_spool(path: Path) -> Generator[Spool]:
    """A fresh ledger at ``path`` (a leftover from a run that died is replaced), deleted on the way out."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(_SCHEMA)
            yield Spool(connection)
    finally:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
