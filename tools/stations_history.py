"""The check history: which station passed or failed on which night, in a SQLite file on the curating machine.

The data repo records only status CHANGES, so a night's diff stays readable; whether a station has
failed seven nights in a row is a question about every night, and that lives here. One row per
station per night: a second run on the same night replaces the first night's row rather than
counting twice.

Everything a run records is one transaction, committed by the caller at the end: a dry run, or a
run that dies half way, leaves the history as it was.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from datetime import date
from typing import TYPE_CHECKING

from stations_model import NightReason, retire_due

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

__all__ = ["History", "open_history"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS night (
    station TEXT NOT NULL,
    night TEXT NOT NULL,
    ok INTEGER NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (station, night)
)
"""


class History:
    """The history of one curating machine, read and written through one connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def record(self, station: str, night: date, reason: NightReason) -> None:
        """What the night said about ``station``; a second word on the same night wins.

        The pass flag is derived from the reason, so a row cannot say "ok" and count as failed.
        """
        self._connection.execute(
            "INSERT INTO night (station, night, ok, reason) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (station, night) DO UPDATE SET ok = excluded.ok, reason = excluded.reason",
            (station, night.isoformat(), int(reason is NightReason.OK), reason.value),
        )

    def consecutive_failures(self, station: str, *, limit: int) -> int:
        """How many of the station's latest recorded nights failed in a row, counting at most ``limit``."""
        rows = self._connection.execute(
            "SELECT ok FROM night WHERE station = ? ORDER BY night DESC LIMIT ?", (station, limit)
        )
        failures = 0
        for (ok,) in rows:
            if ok:
                break
            failures += 1
        return failures

    def retire_due(self, station: str, *, nights: int) -> bool:
        """Whether the station's last ``nights`` recorded nights all failed."""
        return retire_due(self.consecutive_failures(station, limit=nights), nights=nights)

    def newest_night(self) -> date | None:
        """The latest night anything was recorded under; ``None`` when the history is empty."""
        newest = self._connection.execute("SELECT max(night) FROM night").fetchone()[0]
        return None if newest is None else date.fromisoformat(str(newest))

    def prune(self, *, before: date) -> int:
        """Forget every night older than ``before``, so the file does not grow for ever; how many rows went."""
        cursor = self._connection.execute("DELETE FROM night WHERE night < ?", (before.isoformat(),))
        return cursor.rowcount

    def commit(self) -> None:
        """Keep what this run recorded. Closing without it throws the run's records away."""
        self._connection.commit()


@contextmanager
def open_history(path: Path) -> Generator[History]:
    """The history at ``path``, created with its directory when it is not there yet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(_SCHEMA)
        connection.commit()
        yield History(connection)
