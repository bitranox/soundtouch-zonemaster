"""The README the curator puts into the data repo: ``tools/stations_readme.md``.

It describes the published format, so it is held to the models that define it: the field table
names every field of a station line in the line's own key order, and the format it names is the
one ``styles.json`` carries. A field added to the model without a row here fails, and so does a
format bump the README does not follow.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from soundtouch_zonemaster.adapters.files.station_line import SLOT_IDS, STYLES_FORMAT, StationRecord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_settings import CurateSettings

README = Path(__file__).resolve().parents[1] / "tools" / "stations_readme.md"
_FIELD_ROW = re.compile(r"^\| `([a-z_]+)` +\|", re.MULTILINE)


def _text() -> str:
    return README.read_text(encoding="utf-8")


def test_the_field_table_names_every_field_of_a_line_in_its_key_order() -> None:
    assert _FIELD_ROW.findall(_text()) == list(StationRecord.model_fields)


def test_the_format_it_names_is_the_one_styles_json_carries() -> None:
    assert f'"format": {STYLES_FORMAT}' in _text()


def test_it_names_the_first_and_last_style_slot() -> None:
    text = _text()
    assert f"`{SLOT_IDS[0]}`" in text
    assert f"`{SLOT_IDS[-1]}`" in text


def test_it_credits_radio_browser_in_its_own_words() -> None:
    """Quoted from api.radio-browser.info as read on 2026-12-11; no licence is claimed beyond them."""
    text = " ".join(_text().split())
    assert "https://www.radio-browser.info" in text
    assert "https://api.radio-browser.info" in text
    assert '"is completely free and open source"' in text
    assert '"You may use it in free and non free software."' in text
    assert '"You may install it on your own server and mirror all its data."' in text
    assert "public domain" not in text.casefold()


def test_the_vote_rewrite_rule_it_states_uses_the_settings_defaults() -> None:
    defaults = CurateSettings()
    text = " ".join(_text().split())
    assert f"when they cross {defaults.world_floor} (the floor for standing on shelves" in text
    assert f"or {defaults.country_floor} (the floor for being in the library at all)" in text
    assert f"at least {defaults.vote_move_percent} percent and at least {defaults.vote_move_votes} votes" in text


def test_it_is_plain_ascii_markdown() -> None:
    assert _text().isascii()
    assert _text().endswith("\n")
