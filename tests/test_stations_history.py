"""The check history in a real SQLite file: counting failed nights, one row per night, and the transaction.

The file is read back through a SECOND connection wherever the question is what was kept, so a
test cannot pass on rows that live only in the writing connection's open transaction.
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_history import open_history
from stations_model import NightReason

A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"
FIRST = date(2026, 12, 1)


def _night(n: int) -> date:
    return FIRST + timedelta(days=n)


def _rows(path: Path) -> list[tuple[str, str, int, str]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT station, night, ok, reason FROM night ORDER BY station, night").fetchall()


def test_failures_count_back_from_the_latest_night_to_the_last_pass(tmp_path: Path) -> None:
    with open_history(tmp_path / "h.sqlite") as history:
        for n, ok in enumerate([False, True, False, False, False]):
            history.record(A, _night(n), NightReason.OK if ok else NightReason.TIMEOUT)
        assert history.consecutive_failures(A, limit=7) == 3
        assert history.consecutive_failures(B, limit=7) == 0


def test_the_count_reads_no_further_than_its_limit(tmp_path: Path) -> None:
    with open_history(tmp_path / "h.sqlite") as history:
        for n in range(10):
            history.record(A, _night(n), NightReason.REFUSED)
        assert history.consecutive_failures(A, limit=7) == 7


def test_retirement_is_due_on_the_seventh_failed_night_in_a_row(tmp_path: Path) -> None:
    with open_history(tmp_path / "h.sqlite") as history:
        for n in range(6):
            history.record(A, _night(n), NightReason.TIMEOUT)
        assert not history.retire_due(A, nights=7)
        history.record(A, _night(6), NightReason.TIMEOUT)
        assert history.retire_due(A, nights=7)
        history.record(A, _night(7), NightReason.OK)
        assert not history.retire_due(A, nights=7)


def test_a_second_run_on_one_night_replaces_that_night(tmp_path: Path) -> None:
    path = tmp_path / "h.sqlite"
    with open_history(path) as history:
        history.record(A, _night(0), NightReason.TIMEOUT)
        history.record(A, _night(0), NightReason.OK)
        history.commit()
    assert _rows(path) == [(A, "2026-12-01", 1, "ok")]


def test_nothing_is_kept_without_a_commit(tmp_path: Path) -> None:
    path = tmp_path / "h.sqlite"
    with open_history(path) as history:
        history.record(A, _night(0), NightReason.TIMEOUT)
    assert _rows(path) == []
    with open_history(path) as history:
        history.record(A, _night(0), NightReason.TIMEOUT)
        history.commit()
    assert _rows(path) == [(A, "2026-12-01", 0, "timeout")]


def test_pruning_forgets_only_nights_before_the_cut(tmp_path: Path) -> None:
    path = tmp_path / "deeper" / "h.sqlite"
    with open_history(path) as history:
        for n in range(3):
            history.record(A, _night(n), NightReason.OK)
        assert history.prune(before=_night(1)) == 1
        history.commit()
    assert [night for _, night, _, _ in _rows(path)] == ["2026-12-02", "2026-12-03"]


def test_a_night_is_a_pass_exactly_when_its_reason_is_ok(tmp_path: Path) -> None:
    path = tmp_path / "h.sqlite"
    with open_history(path) as history:
        for n, reason in enumerate(NightReason):
            history.record(A, _night(n), reason)
        history.commit()
    assert [(reason, ok) for _, _, ok, reason in _rows(path)] == [
        (reason.value, int(reason is NightReason.OK)) for reason in NightReason
    ]
