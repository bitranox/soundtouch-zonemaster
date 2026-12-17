"""The page's own scripts, run under node against a small fake document: what a person sees.

Each test copies the static files beside a ``package.json`` that makes node read them as ES
modules, serves the API answers from a JSON file, and reads back the text the scripts put on the
page. The fake document (``tests/web_js/fake_dom.mjs``) holds only what these scripts call.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from soundtouch_zonemaster.adapters.web.static import STATIC_ROOT
from soundtouch_zonemaster.domain.browse import PlayOutcome

NODE = shutil.which("node")
RUNNER = Path(__file__).parent / "web_js" / "run_page.mjs"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed; the page's scripts need it to run")

SEP = f" {chr(0x00B7)} "
# What the house answers, as JSON the page reads: wire data, so plain JSON values.
SHELVES: dict[str, object] = {
    "styles": [{"kind": "style", "key": "11", "number": "211", "name": "Pop", "stations": 3}],
    "countries": [{"kind": "country", "key": "1", "number": "31", "name": "DE", "stations": 2, "code": "DE"}],
}
ANSWERS: dict[str, object] = {
    "/api/v1/shelves": SHELVES,
    "/api/v1/favourites": {
        "favourites": [
            {
                "station": "s9",
                "shelf": {"kind": "style", "key": "11"},
                "number": None,
                "name": "Gone",
                "active": False,
            },
        ]
    },
    "/api/v1/channels": {"channels": [{"number": "12", "name": "Twelve", "kind": "radio"}]},
    "/api/v1/shelves/style/11": {
        "shelf": {"kind": "style", "key": "11", "number": "211", "name": "Pop", "stations": 1},
        "only": None,
        "total": 1,
        "facets": [],
        "rows": [{"number": "21117", "short": "2111", "station": "s2", "name": "Wahl", "country": "AT"}],
        "next_after": None,
    },
    "/api/v1/search": {
        "hits": [
            {
                "number": "31211",
                "shelf": {"kind": "country", "key": "1"},
                "station": "s1",
                "name": "Wahl",
                "country": "DE",
            },
            {
                "number": "21112",
                "shelf": {"kind": "style", "key": "11"},
                "station": "s2",
                "name": "Wahl",
                "country": "AT",
            },
        ]
    },
}


def _run(tmp_path: Path, scenario: str) -> Any:
    assert NODE is not None
    copy = tmp_path / "static"
    shutil.copytree(STATIC_ROOT, copy)
    (copy / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")
    shutil.copy(RUNNER.parent / "fake_dom.mjs", copy / "fake_dom.mjs")
    shutil.copy(RUNNER, copy / "run_page.mjs")
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(ANSWERS), encoding="utf-8")
    done = subprocess.run(  # noqa: S603 - the argv is node, a file this test wrote, and a scenario name
        [NODE, str(copy / "run_page.mjs"), str(copy), str(answers), scenario],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_hit_on_a_country_shelf_names_its_country_once(tmp_path: Path) -> None:
    """The shelf's name already is the country's name, so the meta line must not repeat it."""
    shown = _run(tmp_path, "search")
    assert shown["metas"] == [SEP.join(("Germany", "dial 31211")), SEP.join(("Pop", "Austria", "dial 21112"))]


def test_the_not_integrated_notice_goes_when_the_screen_changes(tmp_path: Path) -> None:
    shown = _run(tmp_path, "toast")
    assert "Not integrated yet" in str(shown["raised"])
    assert shown["after"] == ""


def test_only_a_language_the_person_picked_is_kept_for_the_next_visit(tmp_path: Path) -> None:
    """English shown while the house cannot say what it offers is not stored over the person's own choice."""
    shown = _run(tmp_path, "language")
    assert shown["unanswered"] == {"shown": "en", "kept": "de"}, "the fallback overwrote the choice"
    assert shown["recovered"] == {"shown": "de", "kept": "de"}
    assert shown["picked"] == {"shown": "ru", "kept": "ru"}, "the chip's choice is kept"


def test_a_tap_on_play_asks_for_the_number_shown_and_says_what_came_of_it(tmp_path: Path) -> None:
    shown = _run(tmp_path, "playHit")
    assert shown["asked"] == [["POST", "/api/v1/play", "application/json", {"number": "31211"}]], "one tap, one play"
    assert shown["before"] == {"label": "Play Wahl", "busy": "false"}
    assert shown["asking"] == {"label": "Play Wahl", "busy": "true", "toast": "Asking Wahl ..."}
    stop = "Wahl is playing. Stop the house"
    assert shown["after"] == {"label": stop, "busy": "false", "toast": "Playing Wahl", "row": True}
    assert shown["later"] == [5000, 3000], "the notice goes after 5 s, and the status is read once more after 3 s"


def test_every_answer_to_a_play_has_its_words(tmp_path: Path) -> None:
    assert _run(tmp_path, "playTexts") == {
        "playing": "Playing Wahl",
        "instead": "No sound from the station you chose. Playing Second.",
        "waiting": "Wahl plays as soon as a speaker is switched on.",
        "switchedOn": "The house is switched on. Wahl plays as soon as a speaker is switched on.",
        "no_audio": "Wahl gives no sound right now. Nothing was changed.",
        "overtaken": "Another station was chosen in the meantime.",
        "switched_off": "The house was switched off in the meantime.",
        "still_asking": "Still asking Wahl. It plays as soon as it answers.",
        "no_such_number": "No station has this number any more.",
        "busy": "The house is busy. Try again in a moment.",
    }


def test_no_outcome_is_left_without_words(tmp_path: Path) -> None:
    """An outcome the page does not know throws in the middle of a tap, and the person reads nothing."""
    said = set(_run(tmp_path / "play", "playTexts")) | set(_run(tmp_path / "step", "steps")["texts"])
    assert {outcome.value for outcome in PlayOutcome} - said == set()


def test_of_two_stations_tapped_only_the_later_one_is_spoken_of(tmp_path: Path) -> None:
    shown = _run(tmp_path, "playTwo")
    assert shown == {"busy": ["false", "true"], "between": "Asking Wahl ...", "after": "Playing Second"}


def test_every_play_button_asks_for_the_station_it_names(tmp_path: Path) -> None:
    numbers = _run(tmp_path, "playEverywhere")
    assert numbers == ["12", "21117", "12"], "own, shelf (not its rank), main; the gone favourite asks none"


def test_the_power_buttons_show_the_house_switch_and_turn_it(tmp_path: Path) -> None:
    assert _run(tmp_path, "power") == {
        "on": ["true", "true"],
        "off": ["false", "false"],
        "asked": [["/api/v1/switch", {"on": False}], ["/api/v1/switch", {"on": True}]],
        "said": ["The house is switched off.", "The house is switched on."],
        "looks": [5000, 1500, 4000],
    }


def test_every_button_of_what_plays_stops_the_house(tmp_path: Path) -> None:
    shown = _run(tmp_path, "stop")
    assert shown["label"] == "Wahl is playing. Stop the house"
    off, on = ["/api/v1/switch", {"on": False}], ["/api/v1/switch", {"on": True}]
    assert shown["asked"] == [off, off, off, on], "with no number chosen yet, Play only switches the house on"
    assert shown["toast"] == "The house is switched on."


def test_previous_and_next_ask_for_a_step_and_say_where_it_led(tmp_path: Path) -> None:
    shown = _run(tmp_path, "steps")
    assert shown["labels"] == ["Previous station", "Next station"]
    assert shown["asked"] == [["/api/v1/step", steps] for steps in (1, 1, -1, 1, 1, 1, 1)]
    assert shown["texts"] == {
        "asking": "Changing the station ...",
        "playing": "Playing Wahl",
        "stepped": "Another track of Book.",
        "nowhere": "There is no other station to change to.",
        "nobody": "No speaker is in multiroom. Nothing was changed.",
        "not_ready": "The music player is not ready. Nothing was changed.",
        "switched_off": "The house is off. Nothing was changed.",
        "still_asking": "The next station has not answered yet. It plays as soon as it does.",
    }


def test_the_volume_shows_the_house_s_level_and_moves_it_by_the_configured_step(tmp_path: Path) -> None:
    assert _run(tmp_path, "volume") == {
        "level": ["24", "24%"],
        "none": ["-", "0%"],
        "asked": [["/api/v1/volume", -3], ["/api/v1/volume", 3]],
        "looks": [600, 2500],
        "refused": "No speaker is in multiroom.",
    }


def test_the_now_card_says_playing_only_while_a_box_is_in_multiroom(tmp_path: Path) -> None:
    """A switched-on house with no box in multiroom plays nothing: the card says the number is selected."""
    shown = _run(tmp_path, "nowLabel")
    assert shown["off"] == {"label": "Stopped", "plays": False}
    assert shown["nobody"] == {"label": "Selected", "plays": False}, "a box on its own does not play the zone"
    assert shown["one"] == {"label": "Now playing", "plays": True}
