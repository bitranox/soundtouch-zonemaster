"""The page's own scripts, run under node against a small fake document: what a person sees.

Each test copies the static files beside a ``package.json`` that makes node read them as ES
modules, serves the API answers from a JSON file, and reads back the text the scripts put on the
page. The fake document (``tests/web_js/fake_dom.mjs``) holds only what these scripts call.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from soundtouch_zonemaster.adapters.web.static import STATIC_ROOT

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
    "/api/v1/favourites": {"favourites": []},
    "/api/v1/channels": {"channels": []},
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


def _run(tmp_path: Path, scenario: str) -> dict[str, object]:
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
    shown: dict[str, object] = json.loads(done.stdout)
    return shown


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


def test_the_now_card_says_playing_only_while_a_box_is_in_multiroom(tmp_path: Path) -> None:
    """A switched-on house with no box in multiroom plays nothing: the card says the number is selected."""
    shown = _run(tmp_path, "nowLabel")
    assert shown["off"] == {"label": "Stopped", "plays": False}
    assert shown["nobody"] == {"label": "Selected", "plays": False}, "a box on its own does not play the zone"
    assert shown["one"] == {"label": "Now playing", "plays": True}
