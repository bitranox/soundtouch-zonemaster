"""The page's own scripts, run under node against a small fake document: what a person sees.

Each test copies the static files beside a ``package.json`` that makes node read them as ES
modules, serves the API answers from a JSON file, and reads back the text the scripts put on the
page. The fake document (``tests/web_js/fake_dom.mjs``) holds only what these scripts call.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
lazy from collections.abc import Sequence

import pytest

from soundtouch_zonemaster.adapters.web.static import STATIC_ROOT
from soundtouch_zonemaster.application.zone_service.page import PAGE_READ_BOUND_S
from soundtouch_zonemaster.domain.browse import PlayOutcome, WaitReason
from soundtouch_zonemaster.domain.preferences import PreferenceName, checked

PAUSED = "The house is paused. Play goes on from here."
ALL_OFF = "Every speaker in multiroom is switched off."
NOTHING_TO_SWITCH_OFF = "No speaker is in multiroom. Nothing was switched off."
NOTHING_TO_PAUSE = "No speaker is in multiroom. Nothing was paused."
STOPPED = "The house was paused or switched off in the meantime."
PAUSE: list[str | dict[str, str]] = ["/api/v1/pause", {}]
OFF: list[str | dict[str, str]] = ["/api/v1/off", {}]

NODE = shutil.which("node")
RUNNER = Path(__file__).parent / "web_js" / "run_page.mjs"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed; the page's scripts need it to run")

SEP = f" {chr(0x00B7)} "
# What the house answers, as JSON the page reads: wire data, so plain JSON values.
SHELVES: dict[str, object] = {
    "styles": [{"kind": "style", "key": "11", "number": "211", "name": "Pop", "stations": 3}],
    "countries": [{"kind": "country", "key": "1", "number": "31", "name": "DE", "stations": 2, "code": "DE"}],
}
SETTINGS: dict[str, object] = {
    "settings": {
        name: {"value": value, "default": value, "set_by": None}
        for name, value in {
            "dialling.window_s": 0.8,
            "dialling.hold_threshold_s": 1.0,
            "mpd.rewind_s": 20.0,
            "volume.fade_s": 0.8,
            "membership.consoles_allowed": list[str](),
            "membership.idle_off_min": 30.0,
        }.items()
    },
    "consoles": [{"id": "AABBCC0000A5", "name": "Room5", "allowed": False}],
    "version": "9.8.7",
}
ANSWERS: dict[str, object] = {
    "/api/v1/settings": SETTINGS,
    "configured settings": SETTINGS,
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
    # Its own name, read from its catalog: a missing one would show English under the same code.
    assert shown["picked"] == {"shown": "fr", "kept": "fr", "says": "Fran\u00e7ais"}, "the choice is kept"


def test_a_counted_text_takes_the_form_its_language_has_for_it(tmp_path: Path) -> None:
    """French counts nothing as one, and all three put a preposition between a whole million and its noun."""
    assert _run(tmp_path, "millions") == {
        "es": ["0 emisoras", "1 emisora", "2 emisoras", "1000000 de emisoras"],
        "fr": ["0 station", "1 station", "2 stations", "1000000 de stations"],
        "it": ["0 stazioni", "1 stazione", "2 stazioni", "1000000 di stazioni"],
    }


def test_a_tap_on_play_asks_for_the_number_shown_and_says_what_came_of_it(tmp_path: Path) -> None:
    shown = _run(tmp_path, "playHit")
    assert shown["asked"] == [["POST", "/api/v1/play", "application/json", {"number": "31211"}]], "one tap, one play"
    assert shown["before"] == {"label": "Play Wahl", "busy": "false"}
    assert shown["asking"] == {"label": "Play Wahl", "busy": "true", "toast": "Asking Wahl ..."}
    pause = "Wahl is playing. Pause the house"
    assert shown["after"] == {"label": pause, "busy": "false", "toast": "Playing Wahl", "row": True}
    assert shown["icons"] == ["icon-pause"], "the button of the playing row pauses the house, and is drawn so"
    assert shown["later"] == [5000, 3000], "the notice goes after 5 s, and the status is read once more after 3 s"


def test_every_answer_to_a_play_has_its_words(tmp_path: Path) -> None:
    assert _run(tmp_path, "playTexts") == {
        "playing": "Playing Wahl",
        "instead": "No sound from the station you chose. Playing Second.",
        "waiting": "Wahl plays as soon as a speaker is switched on.",
        "waitingPort": "Wahl cannot play yet: another program is using a port the zone needs.",
        "waitingMultiroom": "Wahl plays as soon as a speaker that is on is brought into multiroom.",
        "switchedOn": "The house is switched on. Wahl plays as soon as a speaker is switched on.",
        "no_audio": "Wahl gives no sound right now. Nothing was changed.",
        "overtaken": "Another station was chosen in the meantime.",
        "switched_off": "The house was switched off in the meantime.",
        "stopped": STOPPED,
        "still_asking": "Still asking Wahl. It plays as soon as it answers.",
        "no_such_number": "No station has this number any more.",
        "busy": "The house is busy. Try again in a moment.",
    }


def test_no_outcome_is_left_without_words(tmp_path: Path) -> None:
    """An outcome the page does not know throws in the middle of a tap, and the person reads nothing."""
    said = set(_run(tmp_path / "play", "playTexts")) | set(_run(tmp_path / "step", "steps")["texts"])
    assert {outcome.value for outcome in PlayOutcome} - said == set()


def test_the_volume_bar_is_moved_only_the_way_this_browser_chose(tmp_path: Path) -> None:
    """Backlog [311]: buttons only by default; a bar only its handle drags; or a bar a tap moves."""
    shown = _run(tmp_path, "sliderModes")
    kept = (shown["nothingKept"], shown["nonsenseKept"])
    assert kept == ("buttons", "buttons"), "the default, and for a value it never wrote"
    untouched: dict[str, object] = {"shown": "30%", "back": "30", "asked": []}
    buttons, drag, tap = shown["buttons"], shown["drag"], shown["tap"]
    assert (buttons["main"], buttons["column"], buttons["speakers"]) == ([True], [True], [True]), "no bar anywhere"
    assert (drag["main"], drag["column"], drag["speakers"]) == ([False], [False], [False])
    assert (tap["main"], tap["column"], tap["speakers"]) == ([False], [False], [False])
    assert drag["tapAway"] == untouched, "a tap beside the handle moves nothing, and asks for nothing"
    assert drag["speakerTapAway"] == untouched, "nor on a speaker's bar"
    assert drag["dragFromHandle"] == {"shown": "20%", "back": "20", "asked": ["volume -10"]}
    assert drag["keys"] == {"shown": "25%", "back": "25", "asked": ["volume -5"]}, "the keyboard always moves it"
    assert tap["tapAway"] == {"shown": "10%", "back": "10", "asked": ["volume -10", "volume -10"]}, "as before"
    assert tap["dragFromHandle"] == {"shown": "25%", "back": "25", "asked": ["volume -5"]}, "it follows the finger"
    assert tap["speakerTapAway"]["asked"] == ["speakers/AABBCC0000A1/volume -10"] * 2
    assert [shown[mode]["kept"] for mode in ("buttons", "drag", "tap")] == ["buttons", "drag", "tap"]


def test_a_finger_on_the_handle_drawn_during_a_climb_has_grabbed_it(tmp_path: Path) -> None:
    """In drag mode the handle is measured where it is drawn (the climb's target), not at the level sent."""
    shown = _run(tmp_path, "sliderDuringClimb")
    assert shown["first"] == {"shown": "70%", "asked": [10], "back": "70"}, "a release at 70 sends +10, climbs on"
    assert shown["pending"] == 1, "the climb waits for its next step: the drags below land during it"
    assert shown["tapAway"] == {"shown": "70%", "asked": [], "back": "70"}, "put back under the drawn handle"
    assert shown["pressedOnly"] == {"shown": "70%", "asked": [], "back": "70"}, "a press alone asks for nothing"
    assert shown["stillPending"] == 1, "and the climb goes on"
    assert shown["onTheDrawnHandle"] == {"shown": "80%", "asked": [10], "back": "80"}, "the drag from x 140 is taken"
    assert shown["backToTheSent"] == {"shown": "50%", "asked": [], "back": "50"}
    assert shown["afterIt"] == [], "a release at the level just sent ends the climb, as any release does"


def test_a_bar_dragged_by_its_handle_moves_as_far_as_the_finger_moves_and_never_by_a_press(tmp_path: Path) -> None:
    """A tap, a scroll or a second finger beside the handle sets nothing, and no gesture leaves the number frozen."""
    done = _run(tmp_path, "sliderDrag")
    kept: dict[str, object] = {"asked": [], "end": ["30%", "30"]}
    follows = {"then": "22%"}
    assert done["tapBeside"] == {"shown": ["30%"], **kept, **follows}, "20 px beside its middle, still the handle"
    assert done["wobble"] == {"shown": ["30%"], **kept, **follows}, "a finger's wobble is no move"
    assert done["relative"] == {"shown": ["20%"], "asked": [-10], "end": ["20%", "20"], **follows}, "20 px of 200"
    assert done["thereAndBack"] == {"shown": ["10%"], **kept, **follows}
    assert done["pastTheEnd"] == {"shown": ["0%"], "asked": [-10, -10, -10], "end": ["0%", "0"], **follows}
    assert done["scroll"] == {"shown": ["25%"], **kept, **follows}, "the browser took it for a scroll"
    assert done["captureLost"] == {"shown": ["20%"], **kept, **follows}
    assert done["secondFinger"] == {
        "shown": ["20%", "20%", "20%", "15%"],
        "asked": [-10, -5],
        "end": ["15%", "15"],
        **follows,
    }, "the drag is the first finger's until it lifts"
    assert done["statusDuring"] == {"shown": ["20%"], "asked": [-10], "end": ["20%", "20"], **follows}
    assert done["otherButton"] == {"shown": ["30%"], **kept, **follows}
    assert done["setByAReader"] == {"shown": ["25%"], "asked": [-5], "end": ["25%", "25"], **follows}
    assert done["rightToLeft"] == {"shown": ["20%"], "asked": [-10], "end": ["20%", "20"], **follows}


def test_the_stylesheet_gives_a_dragged_bar_the_finger_and_leaves_the_scroll_to_the_browser() -> None:
    """What the scenario above takes as given: the browser's own slider gets no press, the bar sideways moves only."""
    css = (STATIC_ROOT / "app.css").read_text(encoding="utf-8")
    rules = {selector.strip(): body for selector, body in re.findall(r"(?m)^([^{}@/]+)\{([^{}]*)\}", css)}
    assert "pointer-events: none;" in rules[".volume-track.is-drag .volume-slider"]
    assert "touch-action: pan-y;" in rules[".volume-track.is-drag,\n.volume-track.is-drag::before"]


def test_the_settings_page_offers_the_three_volume_bars_and_keeps_the_choice(tmp_path: Path) -> None:
    shown = _run(tmp_path, "sliderChoice")
    names = ["Buttons only", "Buttons and a slider you drag", "Buttons and a slider you tap"]
    assert shown["offered"] == [[names[0], "true"], [names[1], "false"], [names[2], "false"]]
    assert shown["after"] == [[names[0], "false"], [names[1], "true"], [names[2], "false"]]
    assert shown["kept"] == "drag"


def test_every_reason_to_wait_has_words_of_its_own(tmp_path: Path) -> None:
    """The page knows each reason the house can give; one it does not know reads as no speaker on."""
    texts = _run(tmp_path, "playTexts")
    by_reason = {
        WaitReason.NO_SPEAKER: texts["waiting"],
        WaitReason.NOT_IN_MULTIROOM: texts["waitingMultiroom"],
        WaitReason.ZONE_PORT_HELD: texts["waitingPort"],
    }
    assert set(by_reason) == set(WaitReason), "a new reason needs a text on the page and a case in playTexts"
    assert len(set(by_reason.values())) == len(by_reason)


def test_of_two_stations_tapped_only_the_later_one_is_spoken_of(tmp_path: Path) -> None:
    shown = _run(tmp_path, "playTwo")
    assert shown == {"busy": ["false", "true"], "between": "Asking Wahl ...", "after": "Playing Second"}


def test_every_play_button_asks_for_the_station_it_names(tmp_path: Path) -> None:
    numbers = _run(tmp_path, "playEverywhere")
    assert numbers == ["12", "21117", "12"], "own, shelf (not its rank), main; the gone favourite asks none"


def test_the_power_buttons_switch_every_speaker_in_multiroom_off_and_never_the_house(tmp_path: Path) -> None:
    assert _run(tmp_path, "power") == {
        "on": ["true", "true"],
        "off": ["false", "false"],
        "asked": [OFF, OFF],
        "said": [ALL_OFF, NOTHING_TO_SWITCH_OFF],
        "looks": [20000, 5000, 1500, 4000],
    }, "a speaker has 20 s to go off; the notice stays 5 s, the status is read twice after"


def test_an_answer_that_comes_back_after_a_later_tap_s_is_not_said(tmp_path: Path) -> None:
    """Backlog [266]: the buttons follow the later tap, so the words must too, not the older answer that came last."""
    nothing_to_pause = "No speaker is in multiroom. Nothing was paused."
    assert _run(tmp_path, "lateAnswers") == {
        "off": {"newest": NOTHING_TO_SWITCH_OFF, "last": NOTHING_TO_SWITCH_OFF, "asked": 2},
        "pause": {"newest": nothing_to_pause, "last": nothing_to_pause, "asked": 3},
    }


def test_every_button_of_what_plays_pauses_the_house(tmp_path: Path) -> None:
    shown = _run(tmp_path, "stop")
    assert shown["label"] == "Wahl is playing. Pause the house"
    assert shown["asked"] == [PAUSE, PAUSE, PAUSE], "with no number chosen and nothing playing, Play asks nothing"
    assert shown["paused"] == PAUSED
    assert shown["toast"] == "Choose a station first."


def test_a_paused_house_offers_play_and_goes_on_with_its_number(tmp_path: Path) -> None:
    assert _run(tmp_path, "paused") == {
        "plays": False,
        "label": "Paused",
        "row": "Play Wahl",
        "stops": 0,
        "asked": [["/api/v1/play", {"number": "21117"}]],
    }


def test_no_script_of_the_page_writes_the_house_switch() -> None:
    """The switch is the operator's: the page pauses, or switches its speakers off, and nothing else."""
    scripts = [path.read_text(encoding="utf-8") for path in (STATIC_ROOT / "js").rglob("*.js")]
    assert scripts, "the page's scripts were found"
    assert [script for script in scripts if "/api/v1/switch" in script] == []


def test_a_button_the_finger_or_the_keyboard_is_on_stays_across_a_status_read(tmp_path: Path) -> None:
    """A button built anew on every status loses a press that began on the old one, and the keyboard's focus."""
    shown = _run(tmp_path, "held")
    assert shown["main"] == [True] * 6, "power, previous, next, the main button, the two volume buttons"
    assert shown["column"] == [True] * 5, "the same in the right-hand column, which has no power button"
    assert shown["rows"] == [True] * 2, "a playing row's button and the stop button under it"
    assert shown["picture"] is True, "a picture exchanged under the finger loses the press too"
    assert shown["painted"] == [["4", "Stopped"], ["4", "Stopped"]], "what they show still follows the status"
    assert shown["head"] == ["The house is off", "false"]


ADD, REMOVE = "Add to favorites: {}", "Remove from favorites: {}"


def test_the_heart_beside_the_playing_station_stays_across_a_status_read(tmp_path: Path) -> None:
    """The main screen's and the column's: one button each, which acts on the station that is on now."""
    shown = _run(tmp_path, "heartHeld")
    assert shown["same"] == {"kept": [True, True], "hearts": [[ADD.format("Wahl"), "false", "false"]] * 2}
    assert shown["other"] == {"kept": [True, True], "hearts": [[ADD.format("Third"), "false", "false"]] * 2}
    assert shown["asked"] == [["PUT", "/api/v1/favourites/s3/style/11"]]
    assert shown["focus"] is True
    assert shown["none"] == [True, True], "an own channel is no library station, so it has no heart"


def test_a_saved_star_shows_in_every_heart_though_a_status_read_came_before_its_answer(tmp_path: Path) -> None:
    shown = _run(tmp_path, "starSaved")
    assert shown["onItsWay"] == [[ADD.format("Wahl"), "false", "true"]] * 2, "nothing is shown as saved before it is"
    assert shown["asked"] == 1, "a press while the first is on its way would ask for the same star again"
    assert shown["focus"] is True
    assert shown["saved"] == [[REMOVE.format("Wahl"), "true", "false"]] * 2


def test_a_star_answered_late_marks_its_own_station_and_no_other(tmp_path: Path) -> None:
    shown = _run(tmp_path, "starOvertaken")
    assert shown["other"] == [[ADD.format("Third"), "false", "false"]] * 2
    assert shown["again"] == [REMOVE.format("Wahl"), "true", "false"]
    refusal = "The house is not answering right now."
    assert shown["refused"] == [[REMOVE.format("Wahl"), "true", "false"], refusal], "a refused change changes nothing"


def test_a_star_set_in_a_row_shows_beside_the_playing_station_too(tmp_path: Path) -> None:
    assert _run(tmp_path, "starInARow") == [[REMOVE.format("Wahl"), "true", "false"]] * 2


def test_what_belongs_to_a_speaker_stays_across_a_status_read_that_moves_it(tmp_path: Path) -> None:
    shown = _run(tmp_path, "speakersHeld")
    assert shown["tiles"] == [True] * 2, "each speaker's tile on the main screen"
    assert shown["rows"] == [True] * 8, "quieter, louder, multiroom and power in the right-hand column"
    assert shown["cards"] == [True] * 10, "the five buttons of each card"
    out, inside = "Not in multiroom", "In multiroom"
    assert shown["shown"] == {
        "tiles": [out, inside],
        "dots": ["state-dot state-not_in_multiroom", "state-dot state-in_multiroom"],
        "rows": [["speaker-row state-not_in_multiroom", out], ["speaker-row state-in_multiroom", inside]],
        "groups": ["Room1 into multiroom", "Room2 out of multiroom"],
        "cards": [["speaker-card state-not_in_multiroom", out], ["speaker-card state-in_multiroom", inside]],
        "pairs": ["false", "false", "true", "false"],
        "summary": "2 on, 1 in multiroom",
    }
    assert shown["gone"] == [1, 1], "a speaker the house no longer names goes"


def test_each_speaker_button_asks_the_house_for_that_speaker_alone(tmp_path: Path) -> None:
    shown = _run(tmp_path, "speakerControls")
    first, second = "/api/v1/speakers/AABBCC0000A1", "/api/v1/speakers/AABBCC0000A2"
    assert shown["asked"] == [
        [f"{first}/power", {"on": False}],
        [f"{first}/mode", {"mode": "alone"}],
        [f"{first}/volume", {"step": 2}],
        [f"{first}/volume", {"step": -2}],
        [f"{second}/mode", {"mode": "multiroom"}],
        [f"{second}/power", {"on": False}],
        [f"{first}/mode", {"mode": "multiroom"}],
        [f"{second}/power", {"on": True}],
    ], "a card's power, both modes and both volume steps, then a row's multiroom and power button"
    assert shown["looks"] == [600, 2500], "the status is read again after each answer, the last press's reads kept"
    assert shown["volumeShown"] == [[True], [False], []], "a speaker that is off shows no volume"
    assert shown["rowSteps"] == [[True, True], [False, False], []]
    assert shown["powered"] == ["true", "true"]
    assert shown["keptButtons"] == [0, 0], "the console is listed with no buttons, on its card and in its row"
    assert "Not operated from this page" in shown["keptText"]
    assert shown["refused"] == "This speaker is off."


def test_each_speaker_shows_whether_it_is_on_off_or_not_heard_from(tmp_path: Path) -> None:
    """On, Off and unknown each look and read their own way, and each power button says what it will do."""
    shown = _run(tmp_path, "speakerPower")
    states = ["In multiroom", "Off", "Not heard from yet"]
    assert shown["tiles"] == states, "the main screen's tiles"
    assert shown["cards"] == [
        ["on", states[0], "On", "on", "true", "Switch off Room1"],
        ["standby", states[1], "Off", "standby", "false", "Switch on Room2"],
        ["unknown", states[2], "Unknown", "unknown", "false", "Switch on Room3"],
    ]
    assert shown["rows"] == [
        ["on", states[0], "on", "true", "Switch off Room1"],
        ["standby", states[1], "standby", "false", "Switch on Room2"],
        ["unknown", states[2], "unknown", "false", "Switch on Room3"],
    ]
    assert shown["summary"] == "1 on, 1 in multiroom"


def test_a_speaker_tile_switches_its_speaker_on_a_tap_and_plays_it_alone_on_a_hold(tmp_path: Path) -> None:
    """The main screen's tiles are the speakers' switches; the console is shown and does nothing."""
    shown = _run(tmp_path, "speakerTiles")
    speaker = "/api/v1/speakers/AABBCC0000A{}".format
    # A speaker that is not on shows as off, also when it was taken out of multiroom; only the console,
    # whose power the page never hears, shows its state as it is.
    shown_as = ("in_multiroom", "off", "on_its_own", "not_in_multiroom", "off", "off")
    assert shown["look"] == {
        "tags": ["BUTTON", "BUTTON", "BUTTON", "DIV", "BUTTON", "BUTTON"],
        "dots": [f"state-dot state-{state}" for state in shown_as],
        "edges": list(shown_as),
        "powered": ["true", "false", "true", None, "false", "false"],
        "hint": "Tap: into the house or off. Hold: plays on its own.",
        "manage": [["A", "#/speakers", "Manage"]] * 2,
    }, "the main screen's own button and the tablet column's both lead to the speakers' screen"
    assert shown["done"] == {
        "tap": [[f"{speaker(2)}/power", {"on": True}]],
        "doubleTap": [[f"{speaker(1)}/power", {"on": False}]],
        "keyboard": [[f"{speaker(2)}/power", {"on": False}]],
        "hold": [[f"{speaker(1)}/mode", {"mode": "alone"}]],
        "holdAlone": [[f"{speaker(3)}/mode", {"mode": "multiroom"}]],
        "letGoEarly": [[f"{speaker(3)}/power", {"on": False}]],
        "kept": [],
    }, "a tap switches, a double tap acts once, a hold sends no switch as well, a hold let go early is a tap"
    assert shown["waiting"] == [600], "the hold acts while the finger is still down, after 0.6 s"
    assert shown["menuStopped"] is True, "a held finger opens no long-press menu"


def test_a_swipe_goes_round_the_three_tabs_and_nothing_else_is_a_swipe(tmp_path: Path) -> None:
    """Left is the next tab, right the one before, round past the ends; a screen under Stoebern is Stoebern."""
    shown = _run(tmp_path, "swipeTabs")
    came = "view view-{} enter-from-{}".format
    assert shown["round"] == [
        ["#/browse", came("browse", "right")],
        ["#/speakers", came("speakers", "right")],
        ["#/", came("main", "right")],
        ["#/speakers", came("speakers", "left")],
        ["#/browse", came("browse", "left")],
    ], "left goes on to the next tab and right back, both round past the ends"
    assert shown["fromSearch"] == ["#/speakers", came("speakers", "right")], "the search is part of Stoebern"
    assert shown["fromSettings"] == "#/settings/house", "the settings belong to no tab, so a stroke there goes nowhere"
    assert shown["none"] == {
        "short": "#/",
        "slanted": "#/",
        "slow": "#/",
        "leftEdge": "#/",
        "rightEdge": "#/",
        "twoFingers": "#/",
        "slider": "#/",
        "bar": "#/",
        "tablet": "#/",
    }, "a tap's wobble, a scroll, a resting finger, the phone's own edge strokes, a slider, a pinch and a tablet"
    assert shown["onTile"] == {"hash": "#/browse", "asked": []}, "a stroke over a tile neither holds nor taps it"
    assert shown["tapLater"] == [["/api/v1/speakers/AABBCC0000A1/power", {"on": False}]], (
        "a tap a moment after the stroke is a tap again"
    )


def test_a_press_ends_a_climb_that_was_started_before_the_screen_was_left(tmp_path: Path) -> None:
    """The screen is built anew, and - on it still means that it gets no louder."""
    house, speaker = _run(tmp_path, "climbLeftBehind")
    assert (house[0], house[2:]) == (speaker[0], speaker[2:]) == ([10, 10], [[-2], []])
    assert "0" not in (house[1], speaker[1]), "the new slider shows the level meanwhile"


def test_two_tabs_of_a_browser_go_by_the_same_choice(tmp_path: Path) -> None:
    """The one made last, in whichever tab; one that could not be kept holds for the visit."""
    assert _run(tmp_path, "modesOfTwoTabs") == [["tap", "drag", "tap"], ["spinner", "immediate", "spinner"]]


def test_a_volume_slider_goes_quieter_at_once_and_climbs_louder_in_steps(tmp_path: Path) -> None:
    """Louder never jumps: at most 10 a request, 0.3 s apart, and a press or a new release ends a climb."""
    shown = _run(tmp_path, "volumeSlide")
    assert shown["shown"] == {"value": "30", "label": "House volume", "off": False}
    assert shown["dragged"] == ["45", "45"], "a status read leaves a slider under a finger alone"
    assert shown["firstUp"] == [["volume 10"], 1], "the first step up goes at once, the next waits"
    assert shown["climbed"] == [["volume 5"], 0, "45"]
    assert shown["quieter"] == [["volume -10", "volume -10", "volume -10", "volume -3"], 0], "quieter goes at once"
    assert shown["pressedUp"] == [["volume 10", "volume 2"], 0], "a press of + ends the climb, with its own step"
    assert shown["overtaken"] == [["volume 10", "volume -4"], 0], "a new release ends the climb before it"
    assert shown["speakerLabel"] == "Volume of Room1"
    assert shown["oneSpeaker"] == ["speakers/AABBCC0000A1/volume 10", "speakers/AABBCC0000A1/volume 5"], (
        "a speaker's slider moves that speaker alone"
    )
    assert shown["nothing"] == [True, True, "-"], "no speaker in multiroom: no level, nothing to drag"


def test_a_tap_anywhere_on_a_station_row_plays_it_but_the_heart_only_stars(tmp_path: Path) -> None:
    """The row is the play button; the heart keeps its own press, and a row that cannot play stays still."""
    shown = _run(tmp_path, "rowsPlay")
    played = [["/api/v1/play", {"number": "12"}]]
    assert shown["own"] == {"pressable": True, "row": played, "name": played, "button": played}, "one request a tap"
    assert shown["shelf"] == {
        "heart": ["/api/v1/favourites/s2/style/11"],
        "row": [["/api/v1/play", {"number": "21117"}]],
    }
    assert shown["gone"] == {"pressable": False, "row": []}, "a station gone from the library cannot be played"
    assert shown["playing"] == [PAUSE], "a tap on the row that plays pauses the house"


def test_the_right_hand_column_follows_the_language_chosen_on_the_page(tmp_path: Path) -> None:
    shown = _run(tmp_path, "columnLanguage")
    assert shown["english"] == ["House volume", "Speakers"]
    assert shown["german"] == ["Hauslautstärke", "Lautsprecher"]
    names = ["English", "Deutsch", "\u0420\u0443\u0441\u0441\u043a\u0438\u0439"]
    assert shown["before"] == [[names[0], "true"], [names[1], "false"], [names[2], "false"]]
    assert shown["after"] == [[names[0], "false"], [names[1], "true"], [names[2], "false"]]
    assert shown["title"] == "Einstellungen", "the settings themselves are in the language just picked"


def test_after_a_pause_every_button_acts_on_it_before_a_status_says_so(tmp_path: Path) -> None:
    play = ["/api/v1/play", {"number": "21117"}]
    shown = _run(tmp_path, "afterPause")
    assert shown["shown"] == [False, "Paused"], "the page shows what its buttons act on"
    assert shown["tapped"][:3] == [[PAUSE], [play], [play]], "Pause and then Play plays, the last status unchanged"
    assert shown["tapped"][3] == [PAUSE], "after 5 s the house's own word counts again: it plays, so the button pauses"
    assert shown["undone"] == UNDONE("Multiroom"), "and the page says that the pause it showed did not come"


def test_the_second_press_of_a_double_tap_never_undoes_the_first(tmp_path: Path) -> None:
    """The house answers a switch in some 10 ms, so the second half of a double tap finds the button reversed."""
    shown = _run(tmp_path, "doublePress")
    empty: dict[str, str] = {}
    pause, off = ["POST", "pause", empty], ["POST", "off", empty]
    main, row = ["POST", "play", {"number": "21117"}], ["POST", "play", {"number": "31211"}]
    star = "favourites/s1/country/1"
    assert shown["byFinger"] == {
        "mainStop": {"twice": [pause], "then": [main]},
        "mainPlay": {"twice": [main], "then": [pause]},
        "power": {"twice": [off], "then": [off]},
        "rowPlay": {"twice": [row], "then": [pause]},
        "rowStop": {"twice": [pause], "then": [row]},
        "star": {"twice": [["PUT", star, None]], "then": [["DELETE", star, None]]},
    }, "a press more than half a second after the first is meant, and does what the button says by then"
    assert shown["byKeyboard"] == shown["byFinger"]
    assert shown["rows"] == [row, ["POST", "play", {"number": "21112"}]], "another station is another wish"


def test_a_play_that_plays_ends_the_pause_before_it(tmp_path: Path) -> None:
    asked = [PAUSE, ["/api/v1/play", {"number": "12"}], PAUSE]
    assert _run(tmp_path, "pauseThenPlay") == asked


def test_a_status_that_agrees_with_the_pause_is_believed_from_then_on(tmp_path: Path) -> None:
    assert _run(tmp_path, "agreed") == {"states": [False, False, True], "waiting": 1}, "only the notice waits on"


def test_a_play_still_being_asked_is_forgotten_by_a_pause_and_by_power_off(tmp_path: Path) -> None:
    shown = _run(tmp_path, "whileAsking")
    assert shown["pause"] == {"between": PAUSED, "busy": "false", "after": PAUSED}
    assert shown["off"] == {"between": ALL_OFF, "busy": "false", "after": ALL_OFF}


def test_no_request_waits_for_ever(tmp_path: Path) -> None:
    """A play waits as long as the house says one can take (20 s here) and 2 s for the way; the rest 7 s."""
    shown = _run(tmp_path, "unanswered")
    silent = "The house is not answering right now."
    assert {name: told["said"] for name, told in shown.items()} == dict.fromkeys(shown, silent)
    assert {name: told["waits"] for name, told in shown.items()} == {
        "play": [22000],
        "step": [22000],
        "power": [7000],
        "volume": [7000],
        "status": [7000],
    }
    assert shown["play"]["busy"] == "false", "the button can be tapped again"


def test_an_answer_that_stops_half_way_is_given_up_on(tmp_path: Path) -> None:
    assert _run(tmp_path, "halfAnAnswer") == {"said": "The house is not answering right now."}


def test_a_search_typed_on_ends_the_one_before_it_as_nothing(tmp_path: Path) -> None:
    assert _run(tmp_path, "searchTypedOn") == {"older": None, "newer": True}


def test_the_later_of_pause_and_play_holds_whatever_order_the_answers_come_in(tmp_path: Path) -> None:
    assert _run(tmp_path, "lastWordHolds") == {"playLast": True, "pauseLast": False}


def test_a_play_before_any_status_asks_how_long_one_may_take(tmp_path: Path) -> None:
    shown = _run(tmp_path, "playUnknown")
    assert shown == {"asked": [["/api/v1/play", {"number": "12"}]], "waits": [22000]}


def test_the_page_waits_longer_than_the_service_s_own_bound() -> None:
    script = (STATIC_ROOT / "js" / "api.js").read_text(encoding="utf-8")
    waits = re.search(r"^const READ_WAIT_MS = ([0-9]+);", script, re.MULTILINE)
    assert waits is not None
    assert PAGE_READ_BOUND_S * 1000 < int(waits[1]) <= PAGE_READ_BOUND_S * 1000 + 3000


def test_previous_and_next_ask_for_a_step_and_say_where_it_led(tmp_path: Path) -> None:
    shown = _run(tmp_path, "steps")
    assert shown["labels"] == ["Previous station", "Next station"]
    assert shown["asked"] == [["/api/v1/step", steps] for steps in (1, 1, -1, 1, 1, 1, 1, 1)]
    assert shown["texts"] == {
        "asking": "Changing the station ...",
        "playing": "Playing Wahl",
        "stepped": "Another track of Book.",
        "nowhere": "There is no other station to change to.",
        "nobody": "No speaker is in multiroom. Nothing was changed.",
        "not_ready": "The music player is not ready. Nothing was changed.",
        "switched_off": "The house is off. Nothing was changed.",
        "stopped": STOPPED,
        "still_asking": "The next station has not answered yet. It plays as soon as it does.",
    }


def test_the_volume_shows_the_house_s_level_and_moves_it_by_the_configured_step(tmp_path: Path) -> None:
    assert _run(tmp_path, "volume") == {
        "level": ["24", "24%"],
        "none": ["-", "0%"],
        "asked": [["/api/v1/volume", -3], ["/api/v1/volume", 3]],
        "looks": [3000, 600, 2500],
        "refused": "No speaker is in multiroom.",
    }


def test_the_now_card_says_playing_only_while_a_box_is_in_multiroom(tmp_path: Path) -> None:
    """A switched-on house with no box in multiroom plays nothing: the card says the number is selected."""
    shown = _run(tmp_path, "nowLabel")
    assert shown["off"] == {"label": "Stopped", "plays": False}
    assert shown["paused"] == {"label": "Paused", "plays": False}, "every box still in the zone, and silent"
    assert shown["nobody"] == {"label": "Selected", "plays": False}, "a box on its own does not play the zone"
    assert shown["one"] == {"label": "Now playing", "plays": True}


NOT_BUILT = "Not integrated yet"


def test_the_settings_button_stands_where_the_language_did_and_marks_no_tab(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsEntry")
    link = ["#/settings", "Settings"]
    assert shown["links"] == [[link], [link]], "one in the head, one in the rail"
    assert shown["onMain"] == ["page", None, None]
    assert shown["onSettings"] == [None, None, None]
    assert shown["rail"] == "page", "the rail says where one is"


def test_the_settings_overview_names_every_page_and_every_speaker(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsOverview")
    assert shown["shown"] == [
        ["#/settings/house", "Playing and remote control", "A pause ends after 30 min"],
        ["#/settings/display", "Display", NOT_BUILT],
        ["#/settings/sound", "Sound", NOT_BUILT],
        ["#/settings/alarm", "Alarm", NOT_BUILT],
        ["#/settings/speaker/AABBCC0000A1", "Room1", NOT_BUILT],
        ["#/settings/speaker/AABBCC0000A5", "Room5", "Console without display and bass, does not play with the house"],
        ["#/settings/group", "Combine speakers", NOT_BUILT],
    ]
    assert shown["unknown"] == len(shown["shown"]), "an address nobody has shows the overview"
    assert shown["version"] == "Version 9.8.7", "the release the house said, as one line under the groups"
    assert shown["unread"] == "", "a house that says no version gets none guessed for it"


def test_a_stepper_shows_every_tap_at_once_and_sends_one_request_at_a_time(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsSteppers")
    assert shown["shown"] == ["30 min", "20 s", "0.8 s", "0.8 s", "1.0 s"]
    assert shown["labels"] == ["Less: A pause ends after", "More: A pause ends after"]
    assert shown["atOnce"] == ["45 min", 1], "three taps are three steps on the screen and one request under way"
    assert shown["newest"] == ["45 min", [35, 45]], "the next request carries the newest value, not the one between"
    assert shown["ends"] == {
        "never": ["never", [0]],
        "least": ["never", []],
        "most": ["240 min", []],
        "beyondUp": ["500 min", []],
        "beyondDown": ["495 min", [495]],
        "betweenUp": ["0.7 s", [0.7]],
        "betweenDown": ["0.6 s", [0.6]],
        "tenths": ["0.6 s", [0.6]],
        "fifths": ["0.6 s", [0.6]],
    }, "a value set elsewhere, past the page's own end or between two steps, is stepped from where it is"
    (value, sent), said = shown["refused"]
    assert (value, sent) == ("20 s", [25]), "a refused change goes back to what the house runs on"
    assert said == "The house is busy. Try again in a moment."


def test_every_step_the_page_offers_is_one_the_house_can_hold(tmp_path: Path) -> None:
    ranges = _run(tmp_path, "settingsRanges")
    assert set(ranges) == {name.value for name in PreferenceName} - {PreferenceName.CONSOLES.value}
    for name, one in ranges.items():
        for end in (one["least"], one["most"]):
            assert checked(PreferenceName(name), end) == end, f"{name} cannot hold {end}"


def test_settings_the_house_did_not_say_are_neither_guessed_nor_changed(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsUnread")
    assert shown.pop("says") == ["The house is not answering right now."] * 2, "either button says why nothing happens"
    assert shown == {"value": "-", "line": "Not found.", "asked": [], "consoles": 0}


def test_a_late_answer_never_puts_an_old_setting_back_on_the_screen(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsLate")
    assert shown["shown"] == ["35 min", "40 min"]
    value, sent, said = shown["refused"]
    assert (value, sent) == ("60 min", 1), "what waited is dropped, and the house is asked what it runs on"
    assert said == "The house did not accept this request."


def test_everything_back_puts_back_only_what_somebody_set(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsReset")
    assert shown["before"] == ["30 min", "5 s", "2.0 s", "0.8 s", "1.0 s"]
    assert shown["atOnce"] == ["30 min", "20 s", "0.8 s", "0.8 s", "1.0 s"], "shown before the house has answered"
    values, said, asked = shown["after"]
    assert values == ["30 min", "20 s", "0.8 s", "0.8 s", "1.0 s"]
    assert said == "Everything here is back to its default."
    assert sorted(asked) == [
        ["DELETE", "/api/v1/settings/mpd.rewind_s"],
        ["DELETE", "/api/v1/settings/volume.fade_s"],
    ]
    assert shown["again"] == ["Everything here is at its default already.", []]


def test_a_console_is_let_into_the_house_and_out_again(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsConsole")
    into = ["true", "On", {"value": ["AABBCC0000A5"]}]
    assert shown["title"] == "Room5"
    assert shown["first"] == [into, ["false", "Off", {"value": []}]]
    assert shown["own"] == ["Room5", into, 0], "its own page has the same switch, and no display or sound to set"


def test_a_setting_that_is_not_built_says_so_and_shows_no_value(tmp_path: Path) -> None:
    shown = _run(tmp_path, "settingsPlanned")
    pages = shown["shown"]
    assert [one["title"] for one in pages.values()] == ["Display", "Sound", "Alarm", "Combine speakers", "Room1"]
    for name, one in pages.items():
        assert one["buttons"] > 0, name
        assert one["raised"] == one["buttons"], f"{name}: every button says that it is not built"
        assert one["badges"] == one["cards"], f"{name}: every card says so before it is pressed"
        assert set(one["values"]) <= {"-"}, f"{name} shows a value nobody set"
        assert not one["untranslated"], f"{name} shows a text's key: the catalogs miss it"
    assert shown["asked"] == []
    assert shown["nobody"] == ["The house does not know this speaker.", 0]


# The places each layout has, in the order they are met from the front of the room to the back.
LAYOUT_PLACES = {
    "Stereo (2.0)": ["Left", "Right"],
    "2.1": ["Left", "Right", "Bass"],
    "3.0": ["Left", "Centre", "Right"],
    "3.1": ["Left", "Centre", "Right", "Bass"],
    "4.0": ["Left", "Right", "Back left", "Back right"],
    "4.1": ["Left", "Right", "Bass", "Back left", "Back right"],
    "5.0": ["Left", "Centre", "Right", "Back left", "Back right"],
    "5.1": ["Left", "Centre", "Right", "Bass", "Back left", "Back right"],
    "6.1": ["Left", "Centre", "Right", "Bass", "Back left", "Back centre", "Back right"],
    "7.1": ["Left", "Centre", "Right", "Bass", "Side left", "Side right", "Back left", "Back right"],
}
# The cell of the plan each place is drawn in, whatever the layout.
PLACE_CELLS = {
    "Left": "at-left",
    "Centre": "at-centre",
    "Right": "at-right",
    "Bass": "at-bass",
    "Side left": "at-side-left",
    "Side right": "at-side-right",
    "Back left": "at-back-left",
    "Back centre": "at-back-centre",
    "Back right": "at-back-right",
}


def _plan(name: str) -> dict[str, object]:
    """What the page shows once the layout ``name`` is chosen."""
    says = f"{name}, {len(LAYOUT_PLACES[name])} speakers"
    return {
        "chosen": [name],
        "places": [[place, [PLACE_CELLS[place]]] for place in LAYOUT_PLACES[name]],
        "seats": ["place-seat at-seat"],
        "label": says,
        "said": [[says, "polite"]],
        "kept": True,
    }


def test_each_speaker_layout_draws_its_own_places(tmp_path: Path) -> None:
    """The choice is only drawn: grouping is not built, so nothing is asked of the house or kept."""
    shown = _run(tmp_path, "settingsLayouts")
    assert shown["names"] == list(LAYOUT_PLACES)
    assert shown["opened"] == _plan("Stereo (2.0)"), "stereo is chosen when the page opens"
    for name, one in zip([*LAYOUT_PLACES, "Stereo (2.0)"], shown["pressed"], strict=True):
        assert one == {**_plan(name), "focus": True, "notice": ""}, name
    assert shown["raised"] == [8, 8], "a place still says that it is not built"
    assert (shown["outside"], shown["asked"]) == ([], [])


def test_a_screen_reader_hears_what_each_row_of_choices_is_for(tmp_path: Path) -> None:
    """Else it says "2.1, pressed" and "Deutsch, not pressed", and not what is being chosen."""
    groups = _run(tmp_path, "choiceGroups")
    assert groups == [
        ["group", "Language of this page", 2],
        ["group", "Volume control on this page", 3],
        ["group", "When you press a button", 2],
        ["group", "Layout", 10],
    ]


# ---- what a press shows before the house has done it ----

UNAVAILABLE = "The house is not answering right now."
UNDONE = "{}: that did not work. Shown is what the house last reported.".format
UNCHANGED = "{}: the house had nothing to change. Shown is what it last reported.".format
OUT = {"tile": ["off", "false", False], "row": ["speaker-row state-not_in_multiroom", "false", False]}
IN = {"tile": ["in_multiroom", "true", False], "row": ["speaker-row state-in_multiroom", "true", False]}
ONE_IN = ["1 speaker in multiroom", "true"]
TWO_IN = ["2 speakers in multiroom", "true"]
NONE_IN = ["0 speakers in multiroom", "false"]


def test_a_pressed_speaker_shows_as_on_at_once_and_through_an_old_status(tmp_path: Path) -> None:
    """Every place that shows the speaker says it before the answer, and until a status says it as well."""
    shown = _run(tmp_path, "pressShown")
    looks = shown["looks"]
    wished = {**IN, "house": TWO_IN}
    assert looks["pressed"] == wished, "before the house has answered"
    assert looks["other"] == {**IN, "house": TWO_IN}, "the other speaker as the house reported it"
    assert looks["oldStatus"] == wished, "a status read while the request is under way"
    assert looks["answered"] == wished, "a status that has not caught up with the answer"
    assert looks["onItsWay"] == wished, "on, but still joining"
    in_card = {"state": "In multiroom", "buttons": [["true", False], ["true", False], ["false", False]]}
    assert looks["card"] == {**in_card, "summary": "2 on, 2 in multiroom"}, "the speakers screen says the same"
    assert looks["agreed"] == {**in_card, "summary": "2 on, 2 in multiroom"}
    out_card = {"state": "Off", "buttons": [["false", False], ["false", False], ["false", False]]}
    assert looks["houseAgain"] == {**out_card, "summary": "1 on, 1 in multiroom"}, "after that the house is believed"
    assert shown["asked"] == [["/api/v1/speakers/AABBCC0000A2/power", {"on": True}]]
    assert shown["readsOn"] == [1, 0], "the page goes on reading the status until the speaker is in it"
    assert (shown["toast"], shown["left"]) == ("", 0), "nothing went wrong, and nothing is still waited for"


def test_a_spinner_turns_in_the_pressed_button_until_the_house_reports_it(tmp_path: Path) -> None:
    """The other choice: the button keeps its state and is busy, and a press meanwhile asks nothing again."""
    shown = _run(tmp_path, "pressSpins")
    looks = shown["looks"]
    waiting = {"tile": ["off", "false", True], "row": [OUT["row"][0], "false", True], "house": ONE_IN}
    assert looks["pressed"] == waiting
    assert looks["other"] == {**IN, "house": ONE_IN}, "another speaker's buttons are not busy"
    assert looks["answered"] == waiting, "the answer alone is not the result"
    assert looks["agreed"] == {**IN, "house": TWO_IN}
    assert shown["sameNode"] is True, "the button stays, and the keyboard's focus with it"
    assert looks["card"]["buttons"] == [["true", False], ["true", False], ["false", True]], "only the pressed one"
    assert shown["asked"] == [
        ["/api/v1/speakers/AABBCC0000A2/power", {"on": True}],
        ["/api/v1/speakers/AABBCC0000A1/mode", {"mode": "alone"}],
    ]


def test_a_press_that_fails_or_never_happens_is_taken_back_and_said(tmp_path: Path) -> None:
    """A refusal at once, and a speaker the house has not switched on 20 s after it said it would."""
    shown = _run(tmp_path, "pressUndone")
    assert shown["refused"] == {"look": {**OUT, "house": ONE_IN}, "toast": UNAVAILABLE}
    three = ["3 speakers in multiroom", "true"]
    assert shown["stands"] == [{**IN, "house": three}] * 2
    assert shown["runOut"] == {"looks": [{**OUT, "house": ONE_IN}] * 2, "toast": UNDONE("Room2, Room3")}, "one notice"
    assert shown["atLast"] == {"look": {**IN, "house": TWO_IN}, "toast": ""}, "the house is asked once more"
    assert shown["asked"] == 4


def test_a_second_press_acts_on_what_the_page_shows(tmp_path: Path) -> None:
    """On, then off again before the house answered; a refusal of the first changes nothing any more."""
    shown = _run(tmp_path, "pressTwice")
    speaker = "/api/v1/speakers/AABBCC0000A{}/power".format
    assert shown["asked"] == [[speaker(2), {"on": True}], [speaker(3), {"on": True}], [speaker(2), {"on": False}]]
    looks = shown["looks"]
    assert looks["twice"] == {**OUT, "house": TWO_IN}
    assert looks["other"] == {**IN, "house": TWO_IN}, "a press on one speaker leaves the other's alone"
    assert looks["lateRefusal"] == [{**OUT, "house": TWO_IN}, ""]
    assert looks["otherRefused"] == [{**OUT, "house": ONE_IN}, {**OUT, "house": ONE_IN}, UNAVAILABLE]


def test_a_status_older_than_the_one_shown_changes_nothing(tmp_path: Path) -> None:
    """Reads may come back in another order than they were asked in, or tell of a time before the answer."""
    off = {**OUT, "house": NONE_IN}
    assert _run(tmp_path, "pressStaleRead") == {"behind": off, "last": off}


def test_the_house_s_power_button_shows_every_speaker_off_at_once(tmp_path: Path) -> None:
    """Also one whose switching on is still under way, which the house's own answer leaves out."""
    shown = _run(tmp_path, "pressAllOff")
    looks = shown["looks"]
    assert looks["pressed"] == [{**OUT, "house": NONE_IN}] * 2
    speaker = "/api/v1/speakers/AABBCC0000A2/power"
    wanted = [[speaker, {"on": True}], [speaker, {"on": False}], OFF]
    assert sorted(map(str, shown["asked"])) == sorted(map(str, wanted))
    assert looks["nothing"] == [{**IN, "house": ONE_IN}, NOTHING_TO_SWITCH_OFF]
    assert looks["refused"] == [{**IN, "house": ONE_IN}, UNAVAILABLE]


def test_the_house_s_power_button_turns_a_spinner_when_asked_to(tmp_path: Path) -> None:
    """It and the tiles of the speakers it switches off are busy; a second press asks nothing."""
    shown = _run(tmp_path, "pressAllOffSpins")
    assert shown["power"] == ["true", "true"]
    assert shown["tiles"] == [["in_multiroom", "true", True], OUT["tile"]]
    assert shown["asked"] == [OFF]


def test_quick_volume_presses_add_up_in_the_number_at_once(tmp_path: Path) -> None:
    """The number goes with each press, survives a status in between and ends at what the house reports."""
    shown = _run(tmp_path, "volumeAtOnce")
    assert shown["seen"] == ["22", "24", "26", "24", "24"], "three louder, one quieter, then a status half way"
    assert shown["refused"] == ["22", UNAVAILABLE], "a step the house refused is taken off"
    assert (shown["between"], shown["agreed"], shown["after"]) == ("22", "22", "35")
    assert shown["bottom"] == ["0", "0"], "never below nothing"
    assert shown["top"] == ["99", "100", "100"], "never past the end of the scale"
    assert shown["clipped"] == ["98", ""], "a level that moved, but not as far as asked, is taken as it is"
    assert shown["stuck"] == ["100", "98", UNDONE("House volume")], "one that did not move at all is said"
    assert shown["asked"] == [2, 2, 2, -2, -2, -2, 2, 2, 2, 2]


def test_a_slider_stays_where_the_finger_left_it_also_with_the_spinner_chosen(tmp_path: Path) -> None:
    assert _run(tmp_path, "slideSpins") == [["24", "24"], ["24", "24"], ["31", "31"]]


def test_the_volume_buttons_turn_a_spinner_when_asked_to(tmp_path: Path) -> None:
    """Every press is still a step of its own; the number moves when the house reports it."""
    assert _run(tmp_path, "volumeSpins") == {
        "pressed": ["20", "false", "true"],
        "half": ["22", "false", "true"],
        "agreed": ["24", "false", "false"],
        "asked": 2,
    }


def test_play_shows_its_station_as_taken_at_once_and_says_no_more_than_that(tmp_path: Path) -> None:
    """The row and the main button pause from the press on; the now card promises nothing by name."""
    shown = _run(tmp_path, "playAtOnce")
    stops = "Wahl is playing. Pause the house"
    before = {"row": [False, "play", "false", "Play Wahl"], "main": "pause", "card": ["Now playing", "Radio"]}
    asking = {"row": [True, "pause", "true", "Asking Wahl ..."], "main": "pause", "card": ["One moment ...", "Radio"]}
    assert shown["before"] == before
    assert shown["asking"] == {**asking, "toast": "Asking Wahl ..."}
    assert shown["oldStatus"] == asking
    assert shown["silent"] == {**before, "toast": "Wahl gives no sound right now. Nothing was changed."}
    assert shown["answered"] == {**asking, "row": [True, "pause", "false", stops]}, "until a status names it"
    assert shown["agreed"] == {"row": [True, "pause", "false", stops], "main": "pause", "card": ["Now playing", "Wahl"]}
    paused = {"row": [False, "play", "false", "Play Wahl"], "main": "play", "card": ["Paused", "Wahl"]}
    assert (shown["paused"], shown["pausedAnswered"]) == (paused, paused)
    play: list[object] = ["/api/v1/play", {"number": "31211"}]
    assert shown["asked"] == [play, play, PAUSE]


def test_play_and_pause_turn_a_spinner_when_asked_to(tmp_path: Path) -> None:
    """Each button keeps what it was until the house has said what came of the press."""
    shown = _run(tmp_path, "playSpins")
    assert shown["asking"] == ["play", "true", "pause", "false", "Now playing"]
    assert shown["silent"] == ["play", "false", "pause", "false", "Now playing"]
    assert shown["pausing"] == ["play", "false", "pause", "true", "Now playing"]
    assert shown["paused"] == ["play", "false", "play", "false", "Paused"]


def test_a_pause_that_fails_or_finds_nothing_is_taken_back(tmp_path: Path) -> None:
    """The house still plays then, so the button pauses again."""
    shown = _run(tmp_path, "pauseRefused")
    assert shown["pressed"] == ["play", "Paused"]
    assert shown["refused"] == ["pause", "Now playing", UNAVAILABLE]
    assert shown["nothing"] == ["pause", "Now playing", "No speaker is in multiroom. Nothing was paused."]


def test_play_with_no_speaker_on_never_looks_like_playing(tmp_path: Path) -> None:
    """The press shows as taken, but the button stays Play: nobody hears anything until a speaker is on."""
    shown = _run(tmp_path, "playNobody")
    assert shown["asking"] == ["play", "true", "One moment ...", "Asking Radio ..."]
    assert shown["answered"] == ["play", "false", "Selected", "Radio plays as soon as a speaker is switched on."]


def test_next_and_previous_show_that_the_press_was_taken(tmp_path: Path) -> None:
    """They have no state of their own, so each is busy until its newest press is answered."""
    idle, forward, backward = ["false", "false"], ["false", "true"], ["true", "false"]
    nobody = "No speaker is in multiroom. Nothing was changed."
    assert _run(tmp_path, "stepShown") == [forward, forward, idle, nobody, backward, idle, UNAVAILABLE]


def test_a_heart_fills_at_once_and_a_second_press_empties_it(tmp_path: Path) -> None:
    """The house is asked for one thing after the other, so what it keeps is what the page shows."""
    shown = _run(tmp_path, "heartAtOnce")
    empty, full = ["Add to favorites: Wahl", "false", "false"], ["Remove from favorites: Wahl", "true", "false"]
    assert shown["seen"] == [full, empty, empty, empty]
    assert (shown["before"], shown["methods"]) == (1, ["PUT", "DELETE"]), "one after the other"
    assert shown["refused"] == [empty, UNAVAILABLE]


def test_a_heart_turns_a_spinner_when_asked_to(tmp_path: Path) -> None:
    """It keeps its look until the house has kept the station, and a press meanwhile asks nothing."""
    waiting = ["Add to favorites: Wahl", "false", "true"]
    assert _run(tmp_path, "heartSpins") == {
        "seen": [waiting, waiting],
        "answered": ["Remove from favorites: Wahl", "true", "false"],
        "asked": 1,
    }


def test_the_settings_page_offers_both_answers_to_a_press_and_keeps_the_choice(tmp_path: Path) -> None:
    """At once is the default, also for a word this version does not know; a press counts without a reload."""
    shown = _run(tmp_path, "pressModes")
    at_once, spinner = "Show the change at once", "Show a spinner until it is done"
    assert shown["start"] == [[[at_once, "true"], [spinner, "false"]], False]
    assert shown["shownAtOnce"] == IN["tile"]
    assert shown["picked"] == [[[at_once, "false"], [spinner, "true"]], True, "spinner"]
    assert shown["focus"] is True, "the keyboard stays at the button it pressed"
    assert shown["after"] == ["off", "false", True], "a press under way turns its spinner from here on"


MODES = pytest.mark.parametrize("mode", ["immediate", "spinner"])
ENDS_A_PAUSE = pytest.mark.parametrize("press", ["power", "speakerOn", "multiroom", "play", "step"])
KEEPS_A_PAUSE = pytest.mark.parametrize("press", ["lastOff", "alone"])
PLAYS = ["pause", False, "Now playing", ""]
SELECTED = ["play", False, "Selected", ""]
IS_PAUSED = ["play", False, "Paused", ""]


def _pause_under_way(mode: str) -> list[object]:
    """What a pause shows that the house has not reported: the wished state, or a spinner in its button."""
    return ["play", False, "Paused"] if mode == "immediate" else ["pause", True, "Now playing"]


@MODES
@ENDS_A_PAUSE
def test_a_press_that_ends_a_pause_ends_what_the_page_showed_of_it(tmp_path: Path, press: str, mode: str) -> None:
    """The house never reports that pause, so it is neither shown again nor said to have failed."""
    shown = _run(tmp_path, f"taken/{press}/{mode}")
    over = SELECTED if press == "power" else PLAYS
    assert shown == {"onItsWay": over, "timeUp": over, "arrived": over}


@MODES
@ENDS_A_PAUSE
def test_a_pause_is_not_said_to_have_failed_while_a_press_that_may_end_it_waits(
    tmp_path: Path, press: str, mode: str
) -> None:
    """The house may take longer to answer the press than the page gives a pause to show in the status."""
    shown = _run(tmp_path, f"slow/{press}/{mode}")
    assert shown["waiting"] == ""
    assert shown["after"] == (SELECTED if press == "power" else PLAYS)


@MODES
@ENDS_A_PAUSE
def test_a_refused_press_leaves_the_pause_and_its_own_failure_to_be_said(tmp_path: Path, press: str, mode: str) -> None:
    """Also when the refusal comes after the time the pause had: it has that time again from there."""
    stood = {"refused": [*_pause_under_way(mode), UNAVAILABLE], "timeUp": [*PLAYS[:3], UNDONE("Multiroom")]}
    assert _run(tmp_path, f"refused/{press}/{mode}") == stood
    assert _run(tmp_path / "late", f"refusedLate/{press}/{mode}") == stood


@MODES
@ENDS_A_PAUSE
def test_a_pause_pressed_after_it_is_not_ended_by_the_older_press_s_answer(
    tmp_path: Path, press: str, mode: str
) -> None:
    """Also once the house has reported the later pause while a speaker is still on its way in."""
    shown = _run(tmp_path, f"pausedAgain/{press}/{mode}")
    assert shown["pauses"] == 2, "the second pause is asked for: the press before it may have ended the first"
    assert shown["answered"] == _pause_under_way(mode)
    assert (shown["reported"], shown["timeUp"]) == (IS_PAUSED, IS_PAUSED)


@pytest.mark.parametrize("press", ["power", "speakerOn", "multiroom"])
def test_a_late_status_does_not_bring_back_a_pause_that_is_over(tmp_path: Path, press: str) -> None:
    """Shown at once, that is; with the spinner chosen the page shows what the house reports, as it comes."""
    shown = _run(tmp_path, f"lateStatus/{press}/immediate")
    assert shown == {"late": SELECTED if press == "power" else PLAYS, "elsewhere": IS_PAUSED}


@MODES
@KEEPS_A_PAUSE
def test_a_speaker_taken_out_of_a_paused_house_leaves_it_paused(tmp_path: Path, press: str, mode: str) -> None:
    """The last one switched off, or put on its own: the house goes on reporting its pause."""
    assert _run(tmp_path, f"stillPaused/{press}/{mode}") == {"reported": IS_PAUSED, "timeUp": IS_PAUSED}


@MODES
@pytest.mark.parametrize("press", ["power", "speakerOn", "multiroom"])
def test_a_press_that_changed_nothing_leaves_the_pause(tmp_path: Path, press: str, mode: str) -> None:
    """The house wakes nobody and switches nobody off then, so its pause goes on, and one that fails is said."""
    shown = _run(tmp_path, f"nothing/{press}/{mode}")
    assert shown["answered"] == _pause_under_way(mode)
    unmet = "" if press == "power" else f"{UNCHANGED('Room2')} "  # off, as far as the house has reported
    assert shown["timeUp"][3] == f"{unmet}{UNDONE('Multiroom')}"


@MODES
def test_a_pause_that_is_over_before_it_is_answered_is_not_announced(tmp_path: Path, mode: str) -> None:
    assert _run(tmp_path, f"pauseAnsweredLast/{mode}") == ["", ""]


@MODES
def test_the_power_button_ends_a_pause_in_a_house_nobody_is_left_in(tmp_path: Path, mode: str) -> None:
    assert _run(tmp_path, f"emptyHouseOff/{mode}") == ""


@MODES
def test_an_earlier_play_that_was_played_ended_the_pause_too(tmp_path: Path, mode: str) -> None:
    shown = _run(tmp_path, f"pauseEndedByTheEarlierPlay/{mode}")
    assert shown == {"answered": PLAYS[:3], "timeUp": ""}


@MODES
@pytest.mark.parametrize("press", ["speaker", "pause", "play", "volume"])
def test_nothing_is_said_to_have_failed_while_the_house_cannot_be_asked(tmp_path: Path, press: str, mode: str) -> None:
    """The time of a press runs out unseen: what it shows stands, and the first status that comes decides."""
    came = _run(tmp_path / "came", f"unreachable/{press}/good/{mode}")
    failed = _run(tmp_path / "failed", f"unreachable/{press}/bad/{mode}")
    assert came["away"] == {"same": True, "said": [UNAVAILABLE], "line": UNAVAILABLE}
    assert failed["away"] == came["away"]
    assert (came["back"]["said"], came["back"]["line"]) == ("", "")
    name = {"speaker": "Room2", "volume": "House volume"}.get(press, "Multiroom")
    assert (failed["back"]["said"], failed["back"]["line"]) == (UNDONE(name), "")
    result = {"speaker": IN["tile"], "pause": ["play", False], "play": ["pause", False], "volume": ["22", False]}[press]
    before = {"speaker": OUT["tile"], "pause": ["pause", False], "play": ["pause", False], "volume": ["20", False]}
    part = {"speaker": "tile", "volume": "volume"}.get(press, "main")
    assert (came["back"][part], failed["back"][part]) == (result, before[press])
    for shown in (came, failed):
        assert shown["lookingOn"] == [True, False], "it is looked for until the house answers, and no longer"
        assert shown["again"] == ""


@MODES
def test_a_status_begun_before_the_time_was_up_judges_no_press(tmp_path: Path, mode: str) -> None:
    """Nor one begun before the house's answer; the read the page makes at that moment does."""
    waiting = ["in_multiroom", "true", False] if mode == "immediate" else ["off", "false", True]
    shown = _run(tmp_path, f"unreachable/staleRead/{mode}")
    assert shown == {"wished": waiting, "stale": [[waiting, ""]] * 2, "fresh": [IN["tile"], ""]}


@MODES
def test_presses_that_ran_out_unseen_share_one_notice(tmp_path: Path, mode: str) -> None:
    assert _run(tmp_path, f"unreachable/two/{mode}") == UNDONE("Room2, Room3")


ALONE = ["on_its_own", "true", False]
AT_ITS_SOURCE = ["not_in_multiroom", "true", False]


# What a press shows, what the house reports instead, and the look that has it: the first status (1), or
# the one 3 s after the answer (3) for a speaker that may still be joining.
NOT_MET: dict[str, tuple[Sequence[object], Sequence[object], int]] = {
    "aux": (IN["tile"], AT_ITS_SOURCE, 3),
    "onItsOwn": (IN["tile"], ALONE, 1),
    "offAgain": (IN["tile"], OUT["tile"], 1),
}


@MODES
@pytest.mark.parametrize("press", NOT_MET)
def test_a_press_the_house_had_nothing_to_change_for_ends_at_what_it_reports(
    tmp_path: Path, press: str, mode: str
) -> None:
    """At the next status, and said; one that may still be joining is waited for 3 s, not 20."""
    wished, reported, ends_at = NOT_MET[press]
    looks = _run(tmp_path, f"unchanged/{press}/{mode}")
    assert looks[ends_at] == [reported, UNCHANGED("Room2")]
    assert looks[ends_at + 1 :] == [[reported, ""]] * (4 - ends_at), "it stays so, and nothing failed"
    if mode == "immediate":
        assert [look for look, _ in looks[:ends_at]] == [wished] * ends_at
    else:
        assert all(look[2] for look, _ in looks[:ends_at]), "busy until then"


def test_a_speaker_off_already_when_the_house_is_switched_off_may_still_come_on(tmp_path: Path) -> None:
    """Shown at once, that is: the power button asks for it by itself then, and is told there was nothing to do."""
    looks = _run(tmp_path, "unchanged/offWithTheHouse/immediate")
    assert looks[0] == [OUT["tile"], NOTHING_TO_SWITCH_OFF]
    assert looks[3:] == [[IN["tile"], UNCHANGED("Room2")], [IN["tile"], ""]]


@MODES
@pytest.mark.parametrize(
    ("press", "wished"),
    [("joining", IN["tile"]), ("leaving", ALONE), ("offAlready", OUT["tile"])],
)
def test_a_press_the_house_is_carrying_out_already_does_not_go_back_and_forth(
    tmp_path: Path, press: str, wished: list[object], mode: str
) -> None:
    """Asked for a moment before on another page or at the speaker: shown until the house reports it."""
    looks = _run(tmp_path, f"unchanged/{press}/{mode}")
    assert [notice for _, notice in looks] == [""] * 5
    assert looks[3:] == [[wished, ""]] * 2
    if mode == "immediate":
        assert [look for look, _ in looks] == [wished] * 5
    else:
        assert looks[0][0][2] is True


@MODES
@pytest.mark.parametrize(
    ("press", "level", "asked"), [("oneMoved", "3", "1"), ("partOfTheWay", "3", "1"), ("twoRooms", "15", "14")]
)
def test_a_house_volume_that_moved_a_room_but_not_the_mean_is_no_failure(
    tmp_path: Path, press: str, level: str, asked: str, mode: str
) -> None:
    """The house's number is the rounded mean, so one quiet room of several may leave it as it was."""
    pressed = [asked, False, ""] if mode == "immediate" else [level, True, ""]
    assert _run(tmp_path, f"turned/{press}/{mode}") == [pressed, pressed, [level, False, ""], [level, False, ""]]


@MODES
def test_a_house_volume_that_moved_no_room_is_said_to_have_failed(tmp_path: Path, mode: str) -> None:
    pressed = ["1", False, ""] if mode == "immediate" else ["3", True, ""]
    assert _run(tmp_path, f"turned/noneMoved/{mode}") == [pressed] * 3 + [["3", False, UNDONE("House volume")]]


@MODES
@pytest.mark.parametrize(("press", "level"), [("allAtNothing", "0"), ("allAtFull", "100")])
def test_a_house_volume_with_every_room_at_the_end_stays_there_without_a_word(
    tmp_path: Path, press: str, level: str, mode: str
) -> None:
    """No room can go further, so nothing failed: the number is already what the press asks for."""
    looks = _run(tmp_path, f"turned/{press}/{mode}")
    assert looks == [[level, mode == "spinner", ""]] + [[level, False, ""]] * 3


@MODES
@pytest.mark.parametrize("order", ["playFirst", "playThenStep", "stepThenPlay"])
def test_a_play_a_step_has_overtaken_promises_its_number_no_more(tmp_path: Path, order: str, mode: str) -> None:
    """12, then Previous, back to 11: both worked, in whatever order the house's answers come."""
    plays = ["pause", False, "Now playing", "1 speaker in multiroom"]
    shown = _run(tmp_path, f"steppedBack/{order}/{mode}")
    assert shown == {"answered": [plays, "Playing Eleven"], "reported": plays, "timeUp": [plays, ""]}


@MODES
@pytest.mark.parametrize("order", ["playFirst", "playThenStep", "stepThenPlay"])
def test_what_an_overtaken_play_did_to_the_house_still_shows(tmp_path: Path, order: str, mode: str) -> None:
    """It switched the house on and ended its pause, which the step's answer says nothing of."""
    plays = ["pause", False, "Now playing", "1 speaker in multiroom"]
    off = ["play", False, "Stopped", "The house is off"]
    shown = _run(tmp_path, f"steppedBack/{order}/fromOff/{mode}")
    assert shown["answered"] == [plays if mode == "immediate" else off, "Playing Eleven"]
    assert (shown["reported"], shown["timeUp"]) == (plays, [plays, ""])


@MODES
def test_an_answered_play_is_not_said_to_have_failed_while_a_step_is_out(tmp_path: Path, mode: str) -> None:
    """The step may be why no status names its number; one that moved nothing leaves the number asked for."""
    shown = _run(tmp_path / "slow", f"steppedBack/slow/{mode}")
    assert shown == {"waiting": "", "answered": ["Now playing", "Playing Radio"], "timeUp": ""}
    label = "One moment ..." if mode == "immediate" else "Now playing"
    assert _run(tmp_path / "nowhere", f"steppedBack/nowhere/{mode}") == label


ROOM2_OFF: list[object] = ["/api/v1/speakers/AABBCC0000A2/power", {"on": False}]
BUSY = "The house is busy. Try again in a moment."


@MODES
@pytest.mark.parametrize(("own", "said"), [("taken", ALL_OFF), ("nothing", NOTHING_TO_SWITCH_OFF), ("refused", BUSY)])
def test_the_house_s_off_counts_a_speaker_that_was_just_switched_on(
    tmp_path: Path, own: str, said: str, mode: str
) -> None:
    """Nobody is in multiroom yet, so only that speaker's own answer tells whether anything was switched off."""
    first = _run(tmp_path / "own", f"offBehindAnOn/{own}/ownFirst/{mode}")
    last = _run(tmp_path / "house", f"offBehindAnOn/{own}/houseFirst/{mode}")
    assert ROOM2_OFF in first["asked"], "it is asked by itself: the house's off leaves it out"
    assert OFF in first["asked"]
    assert first["notices"] == ([said, ""] if own == "refused" else ["", said])
    assert last["notices"] == ["", said], "not before both have answered"


@MODES
@pytest.mark.parametrize("order", ["ownFirst", "houseFirst"])
@pytest.mark.parametrize(("own", "said"), [("taken", ALL_OFF), ("nothing", ALL_OFF), ("refused", BUSY)])
def test_a_speaker_that_refused_to_go_off_is_not_said_to_be_off(
    tmp_path: Path, own: str, said: str, order: str, mode: str
) -> None:
    """Room1 went off with the house, but Room2, just switched on, can still come on: its refusal is what stands."""
    shown = _run(tmp_path, f"offAnswered/{own}/{order}/{mode}")
    first = BUSY if (own, order) == ("refused", "ownFirst") else ""
    assert shown["notices"] == [first, said]
    room1, room2 = shown["tiles"]
    spinner = mode == "spinner"
    assert room1 == (["in_multiroom", "true", True] if spinner else ["off", "false", False]), "as the house answered"
    back = ["not_in_multiroom", "true", False]
    going_off = ["not_in_multiroom", "true", True] if spinner else ["off", "false", False]
    assert room2 == (back if own == "refused" else going_off)


@MODES
@pytest.mark.parametrize("changed", ["true", "false"])
def test_one_speaker_going_off_does_not_hide_that_another_refused(tmp_path: Path, changed: str, mode: str) -> None:
    """Two speakers are on their way on: Room2 refuses, then the house answers, then Room3 goes off."""
    assert _run(tmp_path, f"offAnswered/oneOfTwo/{changed}/{mode}")["notices"] == [BUSY, BUSY, BUSY]


@MODES
def test_a_house_off_is_not_said_over_a_later_play(tmp_path: Path, mode: str) -> None:
    """The house has switched off, a speaker's own answer is still out, and a station is tapped meanwhile."""
    asking = "Asking Twelve ..."
    shown = _run(tmp_path, f"offAnswered/laterPlay/{mode}")
    assert shown["notices"] == ["", asking, asking]
    assert {1500, 4000} <= set(shown["looks"][0]), "the speakers are looked at while that answer is still out"


@MODES
def test_a_house_off_is_not_said_over_a_later_press_on_a_speaker(tmp_path: Path, mode: str) -> None:
    """Room2's own "off" is still out: Room3 is tapped and refuses, or Room2 is tapped on again."""
    assert _run(tmp_path / "other", f"offAnswered/otherTapped/{mode}")["notices"] == ["", "", BUSY, BUSY]


def test_a_house_off_is_not_said_once_a_speaker_of_it_is_on_again(tmp_path: Path) -> None:
    """With a spinner the tile still reads as on, so there a second tap asks for off once more."""
    shown = _run(tmp_path, "offAnswered/onAgain/immediate")
    assert shown["notices"] == ["", "", ""]
    assert shown["tiles"][1] == ["in_multiroom", "true", False]


@MODES
def test_a_house_that_refuses_to_go_off_says_so_also_after_a_press_on_a_speaker(tmp_path: Path, mode: str) -> None:
    assert _run(tmp_path, f"offAnswered/houseRefuses/{mode}")["notices"][-1] == BUSY


@pytest.mark.parametrize("order", ["refusedFirst", "refusedLast"])
def test_a_second_press_of_the_power_button_does_not_hide_a_speaker_that_refused(tmp_path: Path, order: str) -> None:
    """Nobody is left in multiroom, but Room2, asked by the first press, can still come on."""
    notices = _run(tmp_path, f"offAnswered/powerAgain/{order}/immediate")["notices"]
    assert notices == ["", "", BUSY if order == "refusedFirst" else "", BUSY]


@pytest.mark.parametrize(
    ("order", "said"), [("oldRefused", ALL_OFF), ("oldTaken", NOTHING_TO_SWITCH_OFF), ("newRefused", BUSY)]
)
def test_an_off_that_a_later_press_replaced_does_not_count(tmp_path: Path, order: str, said: str) -> None:
    """Room2 is asked off, tapped on again and asked off once more: only the second "off" says what became of it."""
    assert _run(tmp_path, f"offAnswered/replaced/{order}/immediate")["notices"][-1] == said


def test_an_off_answered_before_a_second_press_of_the_power_button_is_not_its_doing(tmp_path: Path) -> None:
    """The first press has switched Room2 off; the second one finds nobody and says so."""
    notices = _run(tmp_path, "offAnswered/powerAfterOwn/immediate")["notices"]
    assert notices[1] == ALL_OFF
    assert notices[-1] == NOTHING_TO_SWITCH_OFF


@MODES
def test_a_speaker_s_refusal_to_go_off_does_not_hide_that_a_later_play_is_asked(tmp_path: Path, mode: str) -> None:
    asking = "Asking Twelve ..."
    assert _run(tmp_path, f"offAnswered/refusedBehindPlay/{mode}")["notices"] == ["", asking, asking]


SAID_OF_A_STOP = {
    "power": {"taken": ALL_OFF, "nothing": NOTHING_TO_SWITCH_OFF, "refused": BUSY},
    "pause": {"taken": PAUSED, "nothing": NOTHING_TO_PAUSE, "refused": BUSY},
}
STOPS = pytest.mark.parametrize("press", ["power", "pause"])


@MODES
@STOPS
@pytest.mark.parametrize("answer", ["taken", "nothing", "refused"])
def test_a_play_ended_by_a_stop_is_not_said_to_be_asked_any_more(
    tmp_path: Path, press: str, answer: str, mode: str
) -> None:
    """The power button or a pause ends the play; a tap on a speaker after it leaves the stop's own answer unsaid."""
    asking = "Asking Twelve ..."
    said = SAID_OF_A_STOP[press][answer]
    alone = _run(tmp_path / "alone", f"endedPlay/{press}/{answer}/noTap/{mode}")
    assert alone["notices"] == [asking, "", said, said]
    tapped = _run(tmp_path / "tapped", f"endedPlay/{press}/{answer}/{mode}")
    after = said if answer == "refused" else ""
    assert tapped["notices"] == [asking, "", "", after, after]


@MODES
@STOPS
@pytest.mark.parametrize("order", ["playFirst", "playRefused"])
def test_a_play_ended_by_a_stop_leaves_no_notice_when_it_is_answered_first(
    tmp_path: Path, press: str, order: str, mode: str
) -> None:
    assert _run(tmp_path, f"endedPlay/{press}/{order}/{mode}")["notices"] == ["Asking Twelve ...", "", "", "", ""]


@MODES
@STOPS
def test_what_was_pressed_after_a_stop_keeps_its_notice(tmp_path: Path, press: str, mode: str) -> None:
    """The next play is still being asked, or the speaker tapped has refused, when the stop is answered."""
    later = _run(tmp_path / "play", f"endedPlay/{press}/laterPlay/{mode}")
    assert later["notices"] == ["Asking Twelve ...", "", "", *["Asking Thirteen ..."] * 3]
    refused = _run(tmp_path / "refused", f"endedPlay/{press}/tapRefused/{mode}")
    assert refused["notices"][:4] == ["Asking Twelve ...", "", "", BUSY]
    # A speaker that stays off ends no pause, so then the house's answer is news again.
    last = PAUSED if press == "pause" else BUSY
    assert refused["notices"][4:] == [last, last]


@MODES
@STOPS
def test_a_stop_leaves_what_was_said_over_the_play_s_notice(tmp_path: Path, press: str, mode: str) -> None:
    """A speaker has refused while the play was still being asked: that is what the notice says by then."""
    asking = "Asking Twelve ..."
    assert _run(tmp_path, f"endedPlay/{press}/refusedBefore/{mode}")["notices"] == [asking, asking, BUSY, BUSY]


@MODES
def test_a_pause_is_said_also_after_a_speaker_was_switched_off(tmp_path: Path, mode: str) -> None:
    """Only a sleeping speaker switched on ends a pause: any other press on one leaves the house paused."""
    assert _run(tmp_path, f"pauseBesideTap/{mode}")["notices"] == ["", "", PAUSED]


@MODES
def test_a_speaker_on_its_way_on_goes_off_with_the_house(tmp_path: Path, mode: str) -> None:
    """Also when the house is going off already, and beside a speaker that is in multiroom."""
    beside = _run(tmp_path / "beside", f"offBehindAnOn/withRoom1/{mode}")
    assert ROOM2_OFF in beside["asked"]
    assert beside["notices"] == ["", ALL_OFF]
    assert _run(tmp_path / "twice", f"offTwice/{mode}").count(ROOM2_OFF) == 1


def test_a_pause_that_ends_only_once_the_speaker_is_in_does_not_come_back_before(tmp_path: Path) -> None:
    """The house takes the speaker in first and ends its pause after that, however long the joining takes."""
    plays = "Now playing"
    assert _run(tmp_path, "slowEnd/ends/immediate") == [plays] * 6


@pytest.mark.parametrize("end", ["stays", "neverJoins"])
def test_a_house_that_stays_paused_is_shown_as_paused_in_the_end(tmp_path: Path, end: str) -> None:
    """5 s after the speaker is in, or after the page has given it up."""
    assert _run(tmp_path, f"slowEnd/{end}/immediate")[-1] == "Paused"


@MODES
def test_a_house_volume_press_moves_the_speakers_it_reaches(tmp_path: Path, mode: str) -> None:
    """Each from its own level and no further than the end; one on its own stays. The report decides after that."""
    start, end, later = ["20", "99", "30"], ["24", "100", "30"], ["35", "100", "30"]
    pressed = [["22", "100", "30"], end, end] if mode == "immediate" else [start, start, ["22", "100", "30"]]
    assert _run(tmp_path / "reported", f"houseStep/reported/{mode}") == [*pressed, end, later]
    assert _run(tmp_path / "refused", f"houseStep/refused/{mode}") == [start, UNAVAILABLE]
    assert _run(tmp_path / "stays", f"houseStep/oneStays/{mode}") == [["22", "60", "30"], ""]
    dragged = ["24", "99", "30"]
    then = ["26", "100", "30"] if mode == "immediate" else dragged
    assert _run(tmp_path / "dragged", f"houseStep/dragged/{mode}") == [dragged, then]


def test_house_and_speaker_volume_presses_add_up_at_the_speaker(tmp_path: Path) -> None:
    levels = _run(tmp_path, "houseStep/mixed/immediate")
    assert [level for level, *_ in levels] == ["22", "24", "26", "28"]


@MODES
def test_a_press_on_a_speaker_after_the_house_s_is_said_to_have_failed_by_name(tmp_path: Path, mode: str) -> None:
    """The house's press alone names no speaker; one pressed itself is named, wherever its number came from."""
    levels, said = _run(tmp_path, f"houseStep/noneMove/{mode}")
    assert levels == ["20", "60", "30"]
    assert said.startswith(("House volume, Room1: ", "Room1, House volume: "))


def test_a_house_volume_press_leaves_a_speaker_on_its_way_in_or_out(tmp_path: Path) -> None:
    """The service writes only to the speakers in the zone; one still joining takes the step when it is in."""
    assert _run(tmp_path, "houseStep/onTheWay/immediate") == ["-", "100", "30"]


@MODES
@pytest.mark.parametrize(("joiner", "level"), [("meanMoves", "30"), ("meanAgrees", "22")])
def test_a_speaker_that_joins_does_not_prove_a_house_volume_press(
    tmp_path: Path, joiner: str, level: str, mode: str
) -> None:
    """It changes the mean, but no speaker that was in multiroom at the press has moved."""
    shown = _run(tmp_path, f"joiner/{joiner}/{mode}")
    assert shown == {"notices": ["", "", UNDONE("House volume")], "level": [level, False]}


@MODES
def test_a_house_too_busy_to_judge_a_press_is_said_to_be_busy(tmp_path: Path, mode: str) -> None:
    """The notice and the line under the page name the same reason."""
    assert _run(tmp_path, f"busyWhenDue/{mode}") == [BUSY, BUSY]


@MODES
@pytest.mark.parametrize(("end", "own"), [("came", [IN["tile"], ""]), ("failed", [OUT["tile"], UNDONE("Room3")])])
def test_a_press_due_while_the_house_is_being_asked_gets_a_read_of_its_own(
    tmp_path: Path, end: str, own: list[object], mode: str
) -> None:
    """The read under way tells of a moment before that press's time was up."""
    assert _run(tmp_path, f"dueWhileLooking/{end}/{mode}") == {"older": "", "reads": 2, "own": own}


@pytest.mark.parametrize("second", ["noAudio", "refused", "step"])
def test_a_play_that_comes_to_nothing_leaves_what_the_one_before_did(tmp_path: Path, second: str) -> None:
    """The first switched the house on, and no status says so yet."""
    on = ["pause", "1 speaker in multiroom"]
    assert _run(tmp_path, f"playAfterPlay/{second}/immediate") == [on, on]


@pytest.mark.parametrize("second", ["playing", "waiting"])
def test_a_play_that_works_keeps_what_the_one_before_did(tmp_path: Path, second: str) -> None:
    """Only the first says that it switched the house on: it was on when the second came."""
    on = ["pause", "1 speaker in multiroom"]
    assert _run(tmp_path, f"playAfterPlay/{second}/immediate") == [on, on]


def test_a_play_nobody_hears_ends_what_the_one_before_asked_for(tmp_path: Path) -> None:
    """The house is on 13 now, so the page names 12 no more."""
    assert _run(tmp_path, "playAfterPlay/numberWaiting/immediate") is None


@MODES
def test_a_play_a_status_has_shown_is_over_also_when_the_house_has_left_it(tmp_path: Path, mode: str) -> None:
    """12 worked and was seen, so a later play that comes to nothing does not ask for it again."""
    assert _run(tmp_path, f"playAfterPlay/shownAndLeft/{mode}") == ""


@pytest.mark.parametrize(
    ("order", "numbers"), [("inTurn", ["13", "13"]), ("lastFirst", ["13", "13"]), ("noAudio", ["13", None])]
)
def test_what_a_play_did_counts_also_when_another_was_tapped_before_its_answer(
    tmp_path: Path, order: str, numbers: list[str | None]
) -> None:
    """The first switched the house on, and the second's answer says nothing of that. Which
    number plays after a second one without sound is the next status's to say."""
    shown = _run(tmp_path, f"playOverPlay/{order}/immediate")
    assert shown[-1] == ["pause", "1 speaker in multiroom", numbers[-1]]
    assert shown[0][2] == numbers[0], "the later tap is what is asked for"


@MODES
def test_a_second_house_volume_press_counts_a_speaker_that_joined_since_the_first(tmp_path: Path, mode: str) -> None:
    shown = _run(tmp_path, f"joiner/secondPress/{mode}")
    assert shown == {"said": "", "level": ["31", False]}


def test_a_play_answered_with_the_house_switched_off_ends_what_the_one_before_did(tmp_path: Path) -> None:
    assert _run(tmp_path / "off", "playAfterPlay/switchedOff/immediate")[1] == ["play", "The house is off"]
    assert _run(tmp_path / "reported", "playAfterPlay/reported/immediate") == "Now playing"
