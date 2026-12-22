"""The library verbs, from argv to the house database and back: read-only, and in the envelope."""

import contextlib
import json
import re
import sqlite3
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from library_archive import UNPACKED_CAP, Archive, Line, library_of, styles_json, write_archive
from pydantic import BaseModel, ValidationError
from service_database import created_by_the_service

from soundtouch_zonemaster.adapters.cli.service.library_cmd import PickView, StationView
from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.domain.library import MAX_BAD_FRACTION, SHELF_KEYS, ShelfKind, ShelfOrder
from soundtouch_zonemaster.entry import service_main as main

if TYPE_CHECKING:
    from soundtouch_zonemaster.application.options import ServiceOptions

_LIBRARY_TOML = (
    Path(__file__).resolve().parents[1] / "src/soundtouch_zonemaster/adapters/config/defaultconfig.d/45-library.toml"
)

SHA = "c" * 40
LINES = (
    Line(n=1, country="AT", votes=60, name="Alpenwelle"),
    Line(n=2, country="DE", votes=900, name="Nordstrom"),
)


async def _never(_options: ServiceOptions) -> int:
    raise AssertionError("a library verb must not start the service")


def _run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["soundtouch-zonemaster-service", *argv])
    return main(run_service=_never)


def _envelope(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def _with_a_library(tmp_path: Path) -> str:
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    store = SqlHouseStore(database, log=lambda _k, _t: None)
    store.open(exclusive=True)
    try:
        archive = write_archive(tmp_path / "library.tar.gz", Archive(lines=library_of(LINES)))
        store.replace_library(
            archive,
            sha=SHA,
            order=ShelfOrder(house_countries=(), world_floor=50, country_floor=5),
            max_bad_fraction=MAX_BAD_FRACTION,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    finally:
        store.close()
    return database


def test_status_without_a_library_answers_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    assert _run(monkeypatch, "--json", "--database", database, "library", "status") == 1
    envelope = _envelope(capsys)
    assert (envelope["ok"], envelope["command"], envelope["data"]["library"]) == (
        False,
        "soundtouch-zonemaster-service library status",
        None,
    )


def test_status_reports_the_library_the_house_holds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--json", "--database", database, "library", "status") == 0
    envelope = _envelope(capsys)
    library = envelope["data"]["library"]
    assert envelope["ok"] is True
    assert (library["sha"], library["stations"], library["bad_lines"]) == (SHA, 2, 0)
    assert set(library) == {"sha", "loaded_at", "stations", "bad_lines", "seconds", "stale"}
    assert library["stale"] is False, "loaded a moment ago"


def _plant_the_load_time(database: str, text: str) -> None:
    """Write ``loaded_at`` straight into the SQLite file, the way a day passing (or damage) leaves it."""
    connection = sqlite3.connect(database)
    try:
        with connection:
            connection.execute("UPDATE library_meta SET loaded_at = ?", (text,))
    finally:
        connection.close()


def _age_the_library(database: str, *, by: timedelta) -> None:
    _plant_the_load_time(database, (datetime.now(UTC) - by).isoformat())


def test_status_prints_the_load_time_exactly_as_the_store_keeps_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    kept = "2026-12-13T04:05:06.123456+00:00"
    _plant_the_load_time(database, kept)
    assert _run(monkeypatch, "--json", "--database", database, "library", "status") == 0
    assert _envelope(capsys)["data"]["library"]["loaded_at"] == kept


def test_status_of_a_load_time_that_cannot_be_read_says_stale(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    _plant_the_load_time(database, "not a time")
    assert _run(monkeypatch, "--json", "--database", database, "library", "status") == 0
    library = _envelope(capsys)["data"]["library"]
    assert (library["loaded_at"], library["stale"]) == (None, True)


_STATION = {"id": "x", "name": "x", "url": "http://x.example/", "country": "AT", "status": "active"}


@pytest.mark.parametrize(
    ("view", "fields"),
    [
        (StationView, {**_STATION, "status": "gone"}),
        (PickView, {"dialled": "2111", "shelf": "211", "permanent": "21111", "why": "because", "station": _STATION}),
    ],
    ids=["station-status", "pick-why"],
)
def test_the_views_take_only_the_words_their_enums_have(view: type[BaseModel], fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="Input should be"):
        view.model_validate(fields)
    good = {**fields, "status": "active"} if view is StationView else {**fields, "why": "short"}
    view.model_validate(good)


@pytest.mark.parametrize("case", [(timedelta(hours=23), False), (timedelta(hours=25), True)], ids=["23h", "25h"])
def test_status_says_whether_the_library_is_due_for_an_update(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_config_layers: Path,
    tmp_path: Path,
    case: tuple[timedelta, bool],
) -> None:
    age, stale = case
    database = _with_a_library(tmp_path)
    _age_the_library(database, by=age)
    assert _run(monkeypatch, "--json", "--database", database, "library", "status") == 0
    assert _envelope(capsys)["data"]["library"]["stale"] is stale
    assert _run(monkeypatch, "--database", database, "library", "status") == 0
    line = capsys.readouterr().out.rstrip("\n")
    assert line.endswith(_STALE) is stale


_STALE = ", stale (not loaded in the last day; a data repo without a new commit is not loaded again)"
"""What the human line says of a stale library: the age of the last LOAD, which an unchanged data
repo leaves standing, so it must not read as an update that failed."""


def test_a_stale_library_is_not_said_to_be_failing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    _age_the_library(database, by=timedelta(days=3))
    assert _run(monkeypatch, "--database", database, "library", "status") == 0
    line = capsys.readouterr().out
    assert line.rstrip("\n").endswith(_STALE)
    # Only the words after the database's name: a test's tmp_path is named after the test.
    assert not re.search(r"fail|due for an update", line.split(": library at ", 1)[1])


def test_status_without_a_library_says_when_the_service_asks_for_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    assert _run(monkeypatch, "--database", database, "library", "status") == 1
    assert capsys.readouterr().out == (
        f"{database}: no library yet; the running service asks the data repo library.settle_s seconds "
        "after it starts, then once a day at its update minute, and keeps asking daily while an update "
        "fails\n"
    )


def test_the_config_text_names_the_first_country_numbers_as_they_are_given() -> None:
    match = re.search(r"first country numbers \((\d+), (\d+), \.\.\.\)", _LIBRARY_TOML.read_text())
    assert match is not None
    assert list(match.groups()) == [f"{ShelfKind.COUNTRY.value}{key}" for key in SHELF_KEYS[:2]]


@pytest.mark.parametrize("verb", [("status",), ("show", "2111"), ("shelves",)], ids=["status", "show", "shelves"])
def test_both_verbs_read_while_the_service_holds_the_database(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_config_layers: Path,
    tmp_path: Path,
    verb: tuple[str, ...],
) -> None:
    database = _with_a_library(tmp_path)
    service = SqlHouseStore(database, log=lambda _k, _t: None)
    service.open(exclusive=True)
    try:
        assert _run(monkeypatch, "--json", "--database", database, "library", *verb) == 0
    finally:
        service.close()
    assert _envelope(capsys)["ok"] is True


@pytest.mark.parametrize(
    "expected",
    [
        ("2111", "Nordstrom", "21111", "short"),
        ("2112", "Alpenwelle", "21112", "short"),
        ("21112", "Alpenwelle", "21112", "exact"),
    ],
    ids=["short-1", "short-2", "own-number"],
)
def test_show_names_the_station_a_number_plays_now(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_config_layers: Path,
    tmp_path: Path,
    expected: tuple[str, str, str, str],
) -> None:
    """``expected`` is (number, station, permanent, why): the default order ranks by votes alone."""
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--json", "--database", database, "library", "show", expected[0]) == 0
    pick = _envelope(capsys)["data"]["pick"]
    assert (pick["dialled"], pick["station"]["name"], pick["permanent"], pick["why"]) == expected


def test_show_orders_the_shelf_by_the_configured_house_countries(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    argv = ("--json", "--database", database, "--set", 'library.house_countries=["at"]', "library", "show", "2111")
    assert _run(monkeypatch, *argv) == 0
    assert _envelope(capsys)["data"]["pick"]["station"]["name"] == "Alpenwelle"


def test_show_a_number_that_names_no_station_answers_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--json", "--database", database, "library", "show", "2113") == 1
    envelope = _envelope(capsys)
    assert (envelope["ok"], envelope["data"]["number"], envelope["data"]["pick"]) == (False, "2113", None)


def test_show_a_number_past_every_rank_the_store_holds_answers_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    # Written as a library number, so not a typo to refuse: a rank no station can ever be given,
    # which is the same "plays nothing" any number nobody was given gets.
    database = _with_a_library(tmp_path)
    number = "211" + "6" * 37
    assert len(number) == 40
    assert _run(monkeypatch, "--json", "--database", database, "library", "show", number) == 1
    envelope = _envelope(capsys)
    assert (envelope["ok"], envelope["data"]["number"], envelope["data"]["pick"]) == (False, number, None)


@pytest.mark.parametrize("number", ["11", "21", "211", "2711", "abc", ""])
def test_show_refuses_what_is_no_library_number(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_config_layers: Path,
    tmp_path: Path,
    number: str,
) -> None:
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--json", "--database", database, "library", "show", number) == 2
    envelope = _envelope(capsys)
    assert envelope["ok"] is False
    assert envelope["message"].startswith(f"refused: {number!r} is not a library number")


def test_show_refuses_a_house_countries_setting_out_of_bounds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    argv = ("--json", "--database", database, "--set", 'library.house_countries=["AUT"]', "library", "show", "2111")
    assert _run(monkeypatch, *argv) == 1
    assert _envelope(capsys)["message"].startswith("refused: library.house_countries ")


def test_the_human_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--database", database, "library", "status") == 0
    assert capsys.readouterr().out.startswith(f"{database}: library at ccccccc, 2 stations, 0 bad lines, loaded ")
    assert _run(monkeypatch, "--database", database, "library", "show", "2111") == 0
    assert capsys.readouterr().out == (
        f"{database}: 2111 plays Nordstrom (DE), number 21111, short: http://stream2.example.org/live\n"
    )


_HOSTILE_NAME = "Rock \x1b]0;x\x07\x1b[2J FM"
"""A name that sets a terminal's title and clears its screen when written raw: the data repo is
an outside boundary. A style keeps such a name; a station's is cleaned when a library is loaded, and
again when a stored one is read."""
_HOSTILE_NAME_AS_READ = "Rock ]0;x [2J FM"


def _with_a_hostile_name(tmp_path: Path) -> str:
    """A database whose one station carries :data:`_HOSTILE_NAME`, as one loaded before names were
    cleaned at the import still does: written past the import, which no longer lets it through."""
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    store = SqlHouseStore(database, log=lambda _k, _t: None)
    store.open(exclusive=True)
    try:
        archive = write_archive(tmp_path / "library.tar.gz", Archive(lines=library_of([Line(n=1, votes=60)])))
        store.replace_library(
            archive,
            sha=SHA,
            order=ShelfOrder(house_countries=(), world_floor=50, country_floor=5),
            max_bad_fraction=MAX_BAD_FRACTION,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    finally:
        store.close()
    with contextlib.closing(sqlite3.connect(database)) as raw, raw:
        raw.execute("UPDATE station SET name = ?", (_HOSTILE_NAME,))
    return database


def test_the_human_line_shows_a_stored_station_name_without_its_control_characters(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_hostile_name(tmp_path)
    assert _run(monkeypatch, "--database", database, "library", "show", "2111") == 0
    out = capsys.readouterr().out
    assert not any(ord(character) < 0x20 or 0x7F <= ord(character) < 0xA0 for character in out.rstrip("\n"))
    assert f"plays {_HOSTILE_NAME_AS_READ} (AT)" in out


def test_the_json_envelope_names_a_station_as_the_human_line_does(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_hostile_name(tmp_path)
    assert _run(monkeypatch, "--json", "--database", database, "library", "show", "2111") == 0
    assert _envelope(capsys)["data"]["pick"]["station"]["name"] == _HOSTILE_NAME_AS_READ


def test_a_library_verb_on_a_missing_database_creates_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    missing = tmp_path / "nothing-here.sqlite"
    assert _run(monkeypatch, "--json", "--database", str(missing), "library", "status") == 2
    assert not missing.exists()
    envelope = _envelope(capsys)
    assert (envelope["ok"], envelope["command"]) == (False, "soundtouch-zonemaster-service library status")
    assert "only the service creates the house database" in envelope["message"]


SHELVES = [
    {"number": "211", "kind": "style", "name": "Rock", "stations": 2},
    {"number": "212", "kind": "style", "name": "Jazz", "stations": 0},
    {"number": "213", "kind": "style", "name": "News", "stations": 0},
    {"number": "221", "kind": "style", "name": "Classical", "stations": 0},
    {"number": "311", "kind": "country", "name": "AT", "stations": 1},
    {"number": "312", "kind": "country", "name": "DE", "stations": 1},
]
"""What ``library shelves`` names for :data:`LINES`: every named style slot (a style with no
station still has its number), then each country with a station, in number order."""


def test_shelves_lists_every_style_and_country_shelf_with_its_number(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--json", "--database", database, "library", "shelves") == 0
    envelope = _envelope(capsys)
    assert (envelope["ok"], envelope["command"]) == (True, "soundtouch-zonemaster-service library shelves")
    assert envelope["data"] == {"database": database, "shelves": SHELVES, "countries_left_out": 0}


def test_shelves_counts_by_the_configured_country_floor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    """The counts are the service's own: a country floor above a station's votes takes it off its
    country shelf, so the verb reads the shelf order through the same config layers."""
    database = _with_a_library(tmp_path)
    argv = ("--json", "--database", database, "--set", "library.country_floor=100", "library", "shelves")
    assert _run(monkeypatch, *argv) == 0
    said = _envelope(capsys)["data"]
    countries = [shelf for shelf in said["shelves"] if shelf["kind"] == "country"]
    assert countries == [{"number": "312", "kind": "country", "name": "DE", "stations": 1}]
    assert said["countries_left_out"] == 1


@pytest.mark.parametrize("left_out", [(100, "1 more country has"), (1000, "2 more countries have")])
def test_shelves_human_output_says_how_many_countries_it_leaves_out(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_config_layers: Path,
    tmp_path: Path,
    left_out: tuple[int, str],
) -> None:
    floor, said = left_out
    argv = ("--database", _with_a_library(tmp_path), "--set", f"library.country_floor={floor}", "library", "shelves")
    assert _run(monkeypatch, *argv) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"{said} a number and no station of {floor} votes or more (library.country_floor)"
    )


def test_shelves_without_a_library_answers_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    assert _run(monkeypatch, "--json", "--database", database, "library", "shelves") == 1
    envelope = _envelope(capsys)
    assert (envelope["ok"], envelope["data"]) == (
        False,
        {"database": database, "shelves": [], "countries_left_out": 0},
    )


def test_shelves_on_a_missing_database_creates_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    missing = tmp_path / "nothing-here.sqlite"
    assert _run(monkeypatch, "--json", "--database", str(missing), "library", "shelves") == 2
    assert not missing.exists()
    assert "only the service creates the house database" in _envelope(capsys)["message"]


def test_shelves_human_output_is_a_table(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = _with_a_library(tmp_path)
    assert _run(monkeypatch, "--database", database, "library", "shelves") == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{database}: 6 shelves; dial a shelf's number and a rank, 2111 for the first station of shelf 211",
        "shelf   kind     stations  name",
        "211     style           2  Rock",
        "212     style           0  Jazz",
        "213     style           0  News",
        "221     style           0  Classical",
        "311     country         1  AT",
        "312     country         1  DE",
    ]


def test_shelves_help_says_which_shelves_are_listed_and_that_a_shelf_is_no_number_to_dial(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A style with no station is listed and a country with none is not, and ``211`` alone dials the
    house's own channel 211, so the help may promise neither "every" nor "its number"."""
    assert _run(monkeypatch, "library", "shelves", "--help") == 0
    said = " ".join(capsys.readouterr().out.split())
    assert "every named style, also with no station on it" in said
    assert "every country with at least one station of library.country_floor votes or more" in said
    assert "Dial a shelf's number followed by a rank: 2111 is the first station of shelf 211." in said


def test_shelves_human_output_without_a_library_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    assert _run(monkeypatch, "--database", database, "library", "shelves") == 1
    assert capsys.readouterr().out == f"{database}: no library yet, so no shelves\n"


def test_shelves_human_output_escapes_control_characters_in_a_style_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_config_layers: Path, tmp_path: Path
) -> None:
    """A style's name comes from the data repo's styles.json, the same outside boundary as a
    station's name, so it is escaped in the table the same way and kept as it is in the envelope."""
    database = str(created_by_the_service(tmp_path / "db.sqlite"))
    store = SqlHouseStore(database, log=lambda _k, _t: None)
    store.open(exclusive=True)
    try:
        archive = write_archive(
            tmp_path / "library.tar.gz",
            Archive(lines=library_of(LINES), styles=styles_json({"11": _HOSTILE_NAME})),
        )
        store.replace_library(
            archive,
            sha=SHA,
            order=ShelfOrder(house_countries=(), world_floor=50, country_floor=5),
            max_bad_fraction=MAX_BAD_FRACTION,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    finally:
        store.close()
    assert _run(monkeypatch, "--database", database, "library", "shelves") == 0
    out = capsys.readouterr().out
    assert not any(ord(character) < 0x20 or 0x7F <= ord(character) < 0xA0 for character in out.replace("\n", ""))
    assert "211     style           2  Rock \\x1b]0;x\\x07\\x1b[2J FM" in out
    assert _run(monkeypatch, "--json", "--database", database, "library", "shelves") == 0
    assert _envelope(capsys)["data"]["shelves"][0]["name"] == _HOSTILE_NAME


@pytest.mark.parametrize("flag", ["--json", "--json-bare"])
def test_an_envelope_holds_no_character_a_terminal_acts_on(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_config_layers: Path,
    tmp_path: Path,
    flag: str,
) -> None:
    """JSON escapes the C0 controls itself and leaves DEL, the C1 ones and two line ends as they are."""
    named = "Rock " + "".join(map(chr, (0x1B, 0x7F, 0x85, 0x9B, 0x9F, 0x2028, 0x2029, 0xA1, 0xFC)))
    database = _with_a_library(tmp_path)
    with contextlib.closing(sqlite3.connect(database)) as raw, raw:
        raw.execute("UPDATE style SET name = ? WHERE slot = 11", (named,))
    assert _run(monkeypatch, flag, "--database", database, "library", "shelves") == 0
    out = capsys.readouterr().out
    assert not [hex(ord(c)) for c in out.replace("\n", "") if unicodedata.category(c) in {"Cc", "Zl", "Zp"}]
    assert json.loads(out)["data"]["shelves"][0]["name"] == named
    assert chr(0xFC) in out, "what a terminal only shows stays as it is"
