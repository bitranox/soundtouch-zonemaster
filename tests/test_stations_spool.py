"""One night's ledger, driven through real files: last night's data in, tonight's passes, the merge, the files out.

Every test writes a data directory the way a previous night left it, runs the spool over it and
reads the files back with plain ``json``, so what is judged is what the data repo would hold.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import tracemalloc
from datetime import date
from pathlib import Path

import pytest

from soundtouch_zonemaster.adapters.files.station_line import StationRecord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_model import VoteRewrite
from stations_spool import STAGING, Leftovers, MergeCounts, SpoolError, clear_leftovers, open_spool, stations_dir

NIGHT = date(2026, 12, 11)
VOTES = VoteRewrite(world_floor=50, country_floor=5, min_percent=25, min_votes=10)
"""The defaults of ``tools/curate_stations.toml``: the floors, and a big move of 25 percent and 10 votes."""


def _id(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"


def _rec(n: int, **changes: object) -> StationRecord:
    fields: dict[str, object] = {
        "id": _id(n),
        "name": f"Station {n}",
        "url": f"http://stream.example.org/{n}",
        "codec": "mp3",
        "bitrate": 128,
        "country": "AT",
        "styles": ["21"],
        "votes": 100,
        "status": "active",
        "retired_at": None,
    }
    fields.update(changes)
    return StationRecord.model_validate(fields)


def _last_night(data_dir: Path, *records: StationRecord) -> None:
    folder = stations_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    for record in records:
        with (folder / f"{record.country.lower()}.jsonl").open("a", encoding="utf-8") as out:
            out.write(record.line() + "\n")


def _files(data_dir: Path) -> dict[str, list[dict[str, object]]]:
    return {
        path.stem: [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for path in sorted(stations_dir(data_dir).glob("*.jsonl"))
    }


def _night(data_dir: Path, passed: list[StationRecord], *, due: frozenset[str] = frozenset()) -> MergeCounts:
    with open_spool(data_dir.parent / "spool.sqlite") as spool:
        spool.load_previous(data_dir)
        for record in passed:
            assert spool.first_sight(record.id)
            spool.add_passed(record)
        counts = spool.merge(NIGHT, retire_due=lambda station: station in due, votes=VOTES)
        spool.write(data_dir, world_floor=50)
    return counts


def test_the_first_night_writes_one_file_per_country_in_id_order(tmp_path: Path) -> None:
    data = tmp_path / "data"
    # Names sort against ids on purpose: the ledger groups copies by name, the file is in id order.
    counts = _night(data, [_rec(3, name="Alpha Radio"), _rec(1, name="Zulu Radio"), _rec(2, country="DE")])
    files = _files(data)
    assert list(files) == ["at", "de"]
    assert [r["id"] for r in files["at"]] == [_id(1), _id(3)]
    assert counts.new == 3
    assert not list(stations_dir(data).glob(".*"))


def test_of_two_copies_of_one_programme_only_the_better_is_added(tmp_path: Path) -> None:
    data = tmp_path / "data"
    counts = _night(data, [_rec(1, name="ORF FM4", bitrate=96), _rec(2, name="ORF FM4 HQ", bitrate=192)])
    assert [r["id"] for r in _files(data)["at"]] == [_id(2)]
    assert (counts.new, counts.duplicates_dropped) == (1, 1)


def test_copies_in_two_countries_are_two_stations(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _night(data, [_rec(1, name="Jazz FM"), _rec(2, name="Jazz FM", country="GB")])
    assert {cc: len(rows) for cc, rows in _files(data).items()} == {"at": 1, "gb": 1}


def test_a_copy_already_in_the_library_that_loses_is_retired_not_removed(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(1, name="ORF FM4", bitrate=96))
    counts = _night(data, [_rec(1, name="ORF FM4", bitrate=96), _rec(2, name="ORF FM4 HQ", bitrate=192)])
    rows = {r["id"]: r for r in _files(data)["at"]}
    assert rows[_id(1)]["status"] == "retired"
    assert rows[_id(1)]["retired_at"] == "2026-12-11"
    assert rows[_id(2)]["status"] == "active"
    assert (counts.retired_duplicate, counts.retiring, counts.active_before) == (1, 1, 1)


def test_a_failing_station_keeps_its_line_until_retirement_is_due(tmp_path: Path) -> None:
    data = tmp_path / "data"
    before = _rec(1, votes=77)
    _last_night(data, before, _rec(2))
    counts = _night(data, [], due=frozenset({_id(2)}))
    rows = {r["id"]: r for r in _files(data)["at"]}
    assert json.dumps(rows[_id(1)], separators=(",", ":")) == before.line()
    assert (rows[_id(2)]["status"], rows[_id(2)]["retired_at"]) == ("retired", "2026-12-11")
    assert (counts.kept_failing, counts.retired_failing) == (1, 1)


def test_a_retired_station_that_plays_again_is_active_again(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(
        data,
        _rec(1, status="retired", retired_at=date(2026, 11, 1)),
        _rec(2, status="retired", retired_at=date(2026, 11, 2)),
    )
    counts = _night(data, [_rec(1, votes=300)], due=frozenset({_id(2)}))
    rows = {r["id"]: r for r in _files(data)["at"]}
    assert (rows[_id(1)]["status"], rows[_id(1)]["votes"]) == ("active", 300)
    assert (rows[_id(2)]["status"], rows[_id(2)]["retired_at"]) == ("retired", "2026-11-02")
    assert (counts.reactivated, counts.still_retired, counts.retired_failing, counts.active_before) == (1, 1, 0, 0)


def _winner(n: int = 1, **changes: object) -> StationRecord:
    """The better copy of a programme: 128 kbit/s, named with a quality word that dedupe_key drops."""
    return _rec(n, **{"name": "Radio Example HQ", "bitrate": 128, **changes})


def _loser(n: int = 2, **changes: object) -> StationRecord:
    return _rec(n, **{"name": "Radio Example", "bitrate": 64, **changes})


def test_a_retired_duplicate_stays_retired_while_the_copy_that_beat_it_is_only_failing(tmp_path: Path) -> None:
    """Night one: the winner fails (not yet due) and only the retired loser passes. Night two: both pass."""
    data = tmp_path / "data"
    retired = _loser(status="retired", retired_at=date(2026, 12, 1))
    _last_night(data, _winner(), retired)
    first = _night(data, [_loser()])
    assert json.dumps(next(r for r in _files(data)["at"] if r["id"] == _id(2)), separators=(",", ":")) == retired.line()
    assert (first.reactivated, first.still_retired, first.kept_failing) == (0, 1, 1)
    second = _night(data, [_winner(), _loser()])
    assert {r["id"]: r["status"] for r in _files(data)["at"]} == {_id(1): "active", _id(2): "retired"}
    assert (second.passed_again, second.retired_duplicate, second.still_retired) == (1, 0, 1)


def test_a_new_worse_copy_is_not_added_while_the_better_one_is_only_failing(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _winner())
    counts = _night(data, [_loser()])
    assert [r["id"] for r in _files(data)["at"]] == [_id(1)]
    assert (counts.new, counts.duplicates_dropped, counts.kept_failing) == (0, 1, 1)


@pytest.mark.parametrize(
    ("winner", "due"),
    [
        pytest.param(_winner(), frozenset({_id(1)}), id="retired-tonight"),
        pytest.param(_winner(status="retired", retired_at=date(2026, 11, 1)), frozenset[str](), id="retired-before"),
    ],
)
def test_a_retired_duplicate_comes_back_once_the_copy_that_beat_it_is_retired(
    tmp_path: Path, winner: StationRecord, due: frozenset[str]
) -> None:
    data = tmp_path / "data"
    _last_night(data, winner, _loser(status="retired", retired_at=date(2026, 10, 1)))
    counts = _night(data, [_loser()], due=due)
    assert {r["id"]: r["status"] for r in _files(data)["at"]} == {_id(1): "retired", _id(2): "active"}
    assert counts.reactivated == 1


def test_a_copy_that_passed_tonight_is_judged_by_tonight_s_stream_not_its_old_line(tmp_path: Path) -> None:
    """The winner's line says 192 kbit/s, tonight it streams 64: the retired 128 copy beats it and comes back."""
    data = tmp_path / "data"
    _last_night(data, _winner(bitrate=192), _loser(bitrate=128, status="retired", retired_at=date(2026, 10, 1)))
    counts = _night(data, [_winner(bitrate=64), _loser(bitrate=128)])
    assert {r["id"]: r["status"] for r in _files(data)["at"]} == {_id(1): "retired", _id(2): "active"}
    assert (counts.reactivated, counts.retired_duplicate) == (1, 1)


def test_of_two_active_copies_the_worse_that_passes_stays_active_while_the_better_only_fails(tmp_path: Path) -> None:
    """Both copies were active (data from before the dedupe, or a renamed station); tonight only the worse
    one passes. It is tonight's best and was active, so nothing holds it back: it passes again."""
    data = tmp_path / "data"
    _last_night(data, _winner(), _loser())
    counts = _night(data, [_loser()])
    assert {r["id"]: r["status"] for r in _files(data)["at"]} == {_id(1): "active", _id(2): "active"}
    assert (counts.passed_again, counts.kept_failing, counts.retiring) == (1, 1, 0)


def test_a_held_back_copy_retires_an_active_worse_copy_exactly_as_a_night_the_best_passed_would(
    tmp_path: Path,
) -> None:
    """Both copies were active; tonight the better one fails (not due), the worse one and a new middle one pass.

    The middle copy is held back behind the failing better one and not added. The worse copy lost to it
    and is retired: it is worse than the failing copy too, which stays active, so the library ends as a
    night in which the better copy passed leaves it.
    """
    middle = _rec(3, name="Radio Example", bitrate=96)
    failing, passing = tmp_path / "failing" / "data", tmp_path / "passing" / "data"
    for data in (failing, passing):
        _last_night(data, _winner(), _loser())
    counts = _night(failing, [_loser(), middle])
    _night(passing, [_winner(), _loser(), middle])
    statuses = {r["id"]: r["status"] for r in _files(failing)["at"]}
    assert statuses == {_id(1): "active", _id(2): "retired"}
    assert statuses == {r["id"]: r["status"] for r in _files(passing)["at"]}
    assert (counts.kept_failing, counts.retired_duplicate, counts.duplicates_dropped, counts.new) == (1, 1, 1, 0)


@pytest.mark.parametrize(
    "failing",
    [
        pytest.param(_rec(1, name="Radio Example", bitrate=32), id="a-worse-copy"),
        pytest.param(_winner(country="DE"), id="another-country"),
        pytest.param(_winner(name="Radio Elsewhere HQ"), id="another-programme"),
    ],
)
def test_an_active_failing_station_that_is_no_better_copy_holds_nothing_back(
    tmp_path: Path, failing: StationRecord
) -> None:
    data = tmp_path / "data"
    _last_night(data, failing)
    counts = _night(data, [_loser()])
    assert _id(2) in {r["id"] for rows in _files(data).values() for r in rows}
    assert (counts.new, counts.duplicates_dropped) == (1, 0)


def test_a_station_passing_again_with_only_new_votes_keeps_its_line_byte_for_byte(tmp_path: Path) -> None:
    """Votes move every night; a line rewritten for small moves would make every night's diff the whole file.

    Each move here is about 20 percent and 20 votes: under the 25 percent a move needs, across no floor.
    """
    data = tmp_path / "data"
    _last_night(data, *(_rec(n, votes=100 + n) for n in range(1, 4)))
    before = (stations_dir(data) / "at.jsonl").read_bytes()
    counts = _night(data, [_rec(n, votes=120 + n) for n in range(1, 4)])
    assert (stations_dir(data) / "at.jsonl").read_bytes() == before
    assert counts.passed_again == 3


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "Station Two Renamed"),
        ("url", "http://stream.example.org/moved"),
        ("codec", "aac"),
        ("bitrate", 192),
        ("styles", ["11"]),
        ("homepage", "https://example.org/2"),
        ("favicon", "https://example.org/2.png"),
    ],
)
def test_a_station_passing_again_with_a_field_the_house_acts_on_rewrites_exactly_its_line(
    tmp_path: Path, field: str, value: object
) -> None:
    data = tmp_path / "data"
    _last_night(data, *(_rec(n) for n in range(1, 4)))
    before = (stations_dir(data) / "at.jsonl").read_text(encoding="utf-8").splitlines()
    # 100 to 110 votes: a small move, so only the changed field can rewrite a line.
    _night(data, [_rec(1, votes=110), _rec(2, votes=110, **{field: value}), _rec(3, votes=110)])
    after = (stations_dir(data) / "at.jsonl").read_text(encoding="utf-8").splitlines()
    assert [before[0], before[2]] == [after[0], after[2]], "the other two keep their lines, old votes included"
    assert after[1] == _rec(2, votes=110, **{field: value}).line()


@pytest.mark.parametrize(
    ("stored", "tonight", "rewritten"),
    [
        pytest.param(40, 55, True, id="world-floor-crossed-upward"),
        pytest.param(45, 52, True, id="world-floor-crossed-upward-by-a-small-move"),
        pytest.param(45, 50, True, id="world-floor-reached-exactly"),
        pytest.param(55, 45, True, id="world-floor-crossed-downward"),
        pytest.param(50, 49, True, id="world-floor-left-by-one"),
        pytest.param(3, 6, True, id="country-floor-crossed-upward"),
        pytest.param(6, 4, True, id="country-floor-crossed-downward"),
        pytest.param(100, 130, True, id="big-move-up"),
        pytest.param(100, 125, True, id="big-move-exactly-25-percent"),
        pytest.param(100, 75, True, id="big-move-down"),
        pytest.param(30, 40, True, id="33-percent-and-exactly-10-votes"),
        pytest.param(100, 120, False, id="small-move-20-percent"),
        pytest.param(100, 124, False, id="small-move-just-under-25-percent"),
        pytest.param(100, 76, False, id="small-move-down"),
        pytest.param(20, 28, False, id="40-percent-but-only-8-votes"),
        pytest.param(30, 39, False, id="30-percent-but-only-9-votes"),
    ],
)
def test_votes_alone_rewrite_a_line_only_on_a_big_move(
    tmp_path: Path, stored: int, tonight: int, rewritten: bool
) -> None:
    """A line follows its votes when they cross ``world_floor`` or ``country_floor`` either way, or move by
    25 percent and 10 votes of the line's own votes; the rewrite changes the votes and nothing else."""
    data = tmp_path / "data"
    _last_night(data, _rec(1, votes=stored), _rec(2))
    before = (stations_dir(data) / "at.jsonl").read_text(encoding="utf-8").splitlines()
    counts = _night(data, [_rec(1, votes=tonight), _rec(2)])
    after = (stations_dir(data) / "at.jsonl").read_text(encoding="utf-8").splitlines()
    assert after[0] == (_rec(1, votes=tonight) if rewritten else _rec(1, votes=stored)).line()
    assert after[1] == before[1], "the station whose votes did not move keeps its line"
    assert counts.passed_again == 2


def test_a_vote_move_across_the_world_floor_puts_the_station_on_world_shelves(tmp_path: Path) -> None:
    """Measured before the fix: source votes 40, 80, 4000 over three nights left the line at 40 and the
    station off every world shelf. The write's world count follows the rewritten line."""
    data = tmp_path / "data"
    _last_night(data, _rec(1, votes=40))
    worlds: list[int] = []
    for votes in (80, 4000, 45):
        with open_spool(tmp_path / "spool.sqlite") as spool:
            spool.load_previous(data)
            spool.first_sight(_id(1))
            spool.add_passed(_rec(1, votes=votes))
            spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
            worlds.append(spool.write(data, world_floor=50).world_styles["21"])
    assert worlds == [1, 1, 0]
    assert _files(data)["at"][0]["votes"] == 45


def test_a_kept_line_is_the_file_s_own_bytes_not_a_reserialisation(tmp_path: Path) -> None:
    """A line a person tidied by hand (spacing, key order) still reads as the same station and stays as it is."""
    data = tmp_path / "data"
    folder = stations_dir(data)
    folder.mkdir(parents=True)
    spaced = json.dumps(json.loads(_rec(1).line()), indent=None, separators=(", ", ": "))
    (folder / "at.jsonl").write_text(spaced + "\n", encoding="utf-8")
    _night(data, [_rec(1, votes=110)])  # a small move: votes alone do not rewrite this line
    assert (folder / "at.jsonl").read_text(encoding="utf-8") == spaced + "\n"


def test_a_country_nobody_is_in_any_more_loses_its_file(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(1, country="DE"))
    _night(data, [_rec(1, country="AT")])
    assert list(_files(data)) == ["at"]


def test_a_write_that_fails_half_way_leaves_stations_untouched_and_no_staging(tmp_path: Path) -> None:
    """Every file is complete before any is renamed in: a failure on the second country changes nothing."""
    data = tmp_path / "data"
    _last_night(data, _rec(1), _rec(2, country="DE"))
    before = {p.name: p.read_bytes() for p in stations_dir(data).iterdir()}
    # A directory where the second country's file must go: opening it for writing fails.
    (stations_dir(data / STAGING) / ".de.jsonl.tmp").mkdir(parents=True)
    with open_spool(tmp_path / "spool.sqlite") as spool, pytest.raises(IsADirectoryError):
        spool.load_previous(data)
        for record in (_rec(1, url="http://stream.example.org/new-1"), _rec(2, country="DE", votes=7)):
            spool.first_sight(record.id)
            spool.add_passed(record)
        spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
        spool.write(data, world_floor=50)
    assert {p.name: p.read_bytes() for p in stations_dir(data).iterdir()} == before
    assert sorted(p.name for p in data.iterdir()) == ["stations"], "the staging directory is gone"


def test_the_style_table_is_staged_and_renamed_in_with_the_country_files(tmp_path: Path) -> None:
    data = tmp_path / "data"
    with open_spool(tmp_path / "spool.sqlite") as spool:
        spool.first_sight(_rec(1).id)
        spool.add_passed(_rec(1))
        spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
        spool.write(data, world_floor=50, styles=b'{"format": 1}\n')
    assert (data / "styles.json").read_bytes() == b'{"format": 1}\n'
    assert sorted(p.name for p in data.iterdir()) == ["stations", "styles.json"]


def test_the_readme_is_staged_and_renamed_in_with_the_country_files(tmp_path: Path) -> None:
    data = tmp_path / "data"
    with open_spool(tmp_path / "spool.sqlite") as spool:
        spool.first_sight(_rec(1).id)
        spool.add_passed(_rec(1))
        spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
        spool.write(data, world_floor=50, readme=b"# Stations\n")
    assert sorted(p.name for p in data.iterdir()) == ["README.md", "stations"]
    assert (data / "README.md").read_bytes() == b"# Stations\n"


def test_what_a_killed_run_left_behind_is_cleared(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(1))
    (stations_dir(data) / ".at.jsonl.tmp").write_text("half a file", encoding="utf-8")
    (stations_dir(data / STAGING) / "at.jsonl").parent.mkdir(parents=True)
    (stations_dir(data / STAGING) / "at.jsonl").write_text("a staged file", encoding="utf-8")
    assert clear_leftovers(data) == Leftovers(removed=2, restored=False)
    assert sorted(p.name for p in data.iterdir()) == ["stations"]
    assert sorted(p.name for p in stations_dir(data).iterdir()) == ["at.jsonl"]
    assert clear_leftovers(data) == Leftovers()


# A night whose write is killed (SIGKILL: no finally, no handler) right after the N-th directory
# rename of the swap. Path.rename is the operating system's edge and only the swap calls it; the
# country files and styles.json move with Path.replace.
_KILLED_WRITE = """
import os, pathlib, signal, sys
from datetime import date
sys.path.insert(0, sys.argv[1])
from stations_model import VoteRewrite
from stations_spool import open_spool
VOTES = VoteRewrite(world_floor=50, country_floor=5, min_percent=25, min_votes=10)
from soundtouch_zonemaster.adapters.files.station_line import StationRecord
data, kill_after, record = pathlib.Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
real_rename, renames = pathlib.Path.rename, []
def rename(self, target):
    moved = real_rename(self, target)
    renames.append(target)
    if len(renames) == kill_after:
        os.kill(os.getpid(), signal.SIGKILL)
    return moved
pathlib.Path.rename = rename
with open_spool(data.parent / "spool.sqlite") as spool:
    spool.load_previous(data)
    passed = StationRecord.model_validate_json(record)
    spool.first_sight(passed.id)
    spool.add_passed(passed)
    spool.merge(date(2026, 12, 11), retire_due=lambda _station: False, votes=VOTES)
    spool.write(data, world_floor=50, styles=b'{"format": 1}\\n')
"""


def _killed_write(data: Path, *, kill_after: int, tonight: StationRecord) -> None:
    tools = str(Path(__file__).resolve().parents[1] / "tools")
    argv = [sys.executable, "-c", _KILLED_WRITE, tools, str(data), str(kill_after), tonight.line()]
    done = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=120)  # noqa: S603 - this interpreter and a literal script
    assert done.returncode == -signal.SIGKILL, f"the write was not killed at rename {kill_after}: {done.stderr}"


@pytest.mark.parametrize(
    ("kill_after", "left", "survives"),
    [
        (1, ["stations", "stations.new", "styles.json"], "last night"),
        (2, ["stations.new", "stations.old", "styles.json"], "last night"),
        (3, ["stations", "stations.old", "styles.json"], "tonight"),
    ],
    ids=["staged-moved-out", "live-moved-aside", "new-moved-in"],
)
def test_a_write_killed_between_the_renames_is_settled_by_the_next_start(
    tmp_path: Path, kill_after: int, left: list[str], survives: str
) -> None:
    """Killed before the new stations/ is in place, the next start puts last night's back; after, it keeps tonight's."""
    data = tmp_path / "data"
    _last_night(data, _rec(1), _rec(2, country="DE"))
    last_night = {p.name: p.read_bytes() for p in stations_dir(data).iterdir()}
    _killed_write(data, kill_after=kill_after, tonight=_rec(3, country="CH"))
    assert sorted(p.name for p in data.iterdir() if p.name != STAGING) == left
    leftovers = clear_leftovers(data)
    assert leftovers.restored is (kill_after == 2)
    assert sorted(p.name for p in data.iterdir()) == ["stations", "styles.json"]
    files = {p.name: p.read_bytes() for p in stations_dir(data).iterdir()}
    if survives == "last night":
        assert files == last_night
    else:  # tonight's library: last night's two stations carried, and the one that passed tonight
        assert sorted(files) == ["at.jsonl", "ch.jsonl", "de.jsonl"]
    assert clear_leftovers(data) == Leftovers(removed=0, restored=False)


def test_a_write_failing_between_the_renames_puts_last_night_back_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error, unlike a kill, is caught: the library is back in place before the error leaves the write."""
    data = tmp_path / "data"
    _last_night(data, _rec(1))
    before = (stations_dir(data) / "at.jsonl").read_bytes()
    real_rename = Path.rename

    def rename(self: Path, target: Path) -> Path:
        if self.name == "stations.new":
            raise OSError("the disk went away")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    with open_spool(tmp_path / "spool.sqlite") as spool, pytest.raises(OSError, match="disk went away"):
        spool.load_previous(data)
        spool.first_sight(_rec(1).id)
        spool.add_passed(_rec(1, url="http://stream.example.org/moved"))
        spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
        spool.write(data, world_floor=50)
    assert sorted(p.name for p in data.iterdir()) == ["stations"]
    assert [p.name for p in stations_dir(data).iterdir()] == ["at.jsonl"]
    assert (stations_dir(data) / "at.jsonl").read_bytes() == before


def test_the_whole_stations_directory_is_swapped_so_nothing_of_last_night_lingers(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(1, country="DE"))
    (stations_dir(data) / "notes.txt").write_text("not the curator's", encoding="utf-8")
    _night(data, [_rec(1, country="AT")])
    assert sorted(p.name for p in stations_dir(data).iterdir()) == ["at.jsonl"]


def test_the_write_counts_countries_shelves_and_unmatched(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(9, status="retired", retired_at=date(2026, 11, 1)))
    with open_spool(tmp_path / "spool.sqlite") as spool:
        spool.load_previous(data)
        for record in (
            _rec(1, styles=["11", "21"]),
            _rec(2, styles=[], country="DE"),
            _rec(3, styles=["21"], votes=49),
        ):
            spool.first_sight(record.id)
            spool.add_passed(record)
        spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
        written = spool.write(data, world_floor=50)
    assert (written.active, written.retired, written.unmatched, written.files) == (3, 1, 1, 2)
    assert dict(written.countries) == {"AT": 2, "DE": 1}
    assert dict(written.styles) == {"11": 1, "21": 2}
    assert dict(written.world_styles) == {"11": 1, "21": 1}


def test_a_station_offered_twice_is_taken_once_and_the_unoffered_are_named(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(1), _rec(2))
    with open_spool(tmp_path / "spool.sqlite") as spool:
        spool.load_previous(data)
        assert spool.first_sight(_id(1))
        assert not spool.first_sight(_id(1))
        assert spool.was_seen(_id(1))
        assert not spool.was_seen(_id(2))
        assert list(spool.previous_not_seen()) == [_id(2)]


def test_a_line_the_curator_did_not_write_is_refused_by_place(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _last_night(data, _rec(1))
    with (stations_dir(data) / "at.jsonl").open("a", encoding="utf-8") as out:
        out.write('{"id": "x"}\n')
    with (
        open_spool(tmp_path / "spool.sqlite") as spool,
        pytest.raises(SpoolError, match=r"at\.jsonl:2: not a station line"),
    ):
        spool.load_previous(data)


def test_the_ledger_is_deleted_after_the_night_and_a_leftover_replaced(tmp_path: Path) -> None:
    path = tmp_path / "spool.sqlite"
    path.write_bytes(b"left by a run that died")
    with open_spool(path) as spool:
        assert spool.first_sight(_id(1))
    assert not path.exists()


def _peak_of_a_night(tmp_path: Path, n: int) -> int:
    data = tmp_path / f"data-{n}"
    _last_night(data, *(_rec(k, country="AT" if k % 2 else "DE") for k in range(n)))
    tracemalloc.start()
    try:
        with open_spool(tmp_path / f"spool-{n}.sqlite") as spool:
            spool.load_previous(data)
            for k in range(n):
                record = _rec(k, country="AT" if k % 2 else "DE", votes=101)
                spool.first_sight(record.id)
                spool.add_passed(record)
            spool.merge(NIGHT, retire_due=lambda _station: False, votes=VOTES)
            spool.write(data, world_floor=50)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_night_holds_one_station_at_a_time(tmp_path: Path) -> None:
    _peak_of_a_night(tmp_path, 200)  # warm: imports, pydantic schemas and caches are built once, outside the measure
    small = _peak_of_a_night(tmp_path, 1_000)
    large = _peak_of_a_night(tmp_path, 10_000)
    assert large < small * 1.5, f"peak {small} bytes at 1,000 stations, {large} at 10,000"


# The night as a child process runs it: the spool over last night's files, one changed vote per
# station, the merge and the write. Kept to the spool's own imports, so the child's peak is the
# write's and not pytest's.
_RSS_NIGHT = """
import sys
from datetime import date
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from stations_model import VoteRewrite
from stations_spool import open_spool
VOTES = VoteRewrite(world_floor=50, country_floor=5, min_percent=25, min_votes=10)
from soundtouch_zonemaster.adapters.files.station_line import StationRecord
data, count = Path(sys.argv[2]), int(sys.argv[3])
with open_spool(data.parent / "spool.sqlite") as spool:
    spool.load_previous(data)
    for k in range(count):
        record = StationRecord.model_validate({
            "id": f"00000000-0000-4000-8000-{k:012x}", "name": f"Station {k}",
            "url": f"http://stream.example.org/{k}", "codec": "mp3", "bitrate": 128,
            "country": "AT" if k % 2 else "DE", "styles": ["21"], "votes": 101,
            "status": "active", "retired_at": None,
        })
        spool.first_sight(record.id)
        spool.add_passed(record)
    spool.merge(date(2026, 12, 11), retire_due=lambda _station: False, votes=VOTES)
    spool.write(data, world_floor=50)
"""

# Asks the night's child for its peak resident size. The launcher is small on purpose: a child
# forked straight from pytest would report pytest's own peak as its starting point.
_RSS_LAUNCHER = """
import resource, subprocess, sys
subprocess.run([sys.executable, "-c", sys.argv[1], *sys.argv[2:]], check=True)
print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
"""


def _peak_kib_of_a_night_in_a_child(tmp_path: Path, n: int) -> int:
    data = tmp_path / f"rss-{n}" / "data"
    _last_night(data, *(_rec(k, country="AT" if k % 2 else "DE") for k in range(n)))
    tools = str(Path(__file__).resolve().parents[1] / "tools")
    argv = [sys.executable, "-c", _RSS_LAUNCHER, _RSS_NIGHT, tools, str(data), str(n)]
    done = subprocess.run(argv, check=True, capture_output=True, text=True, timeout=300)  # noqa: S603 - this interpreter and two literal scripts
    return int(done.stdout.strip().splitlines()[-1])


def test_the_write_s_peak_resident_size_does_not_grow_with_the_library(tmp_path: Path) -> None:
    """Measured as the kernel sees it, in a child of its own: ten times the stations, not ten times the memory.

    The ratio alone is loose here: the interpreter's own ~30 MB make 1.5 times it a 15 MB allowance,
    and holding all 10,000 parsed records added about 18 MB in a probe. So the growth between the two
    sizes is bounded as well; a streaming write measured 3 to 4 MB of it (SQLite's page cache filling)
    and none more from 10,000 to 40,000 stations.
    """
    small = _peak_kib_of_a_night_in_a_child(tmp_path, 1_000)
    large = _peak_kib_of_a_night_in_a_child(tmp_path, 10_000)
    measured = f"peak {small} KiB at 1,000 stations, {large} KiB at 10,000"
    assert large <= small * 1.5 + 8 * 1024, measured
    assert large - small <= 8 * 1024, measured
