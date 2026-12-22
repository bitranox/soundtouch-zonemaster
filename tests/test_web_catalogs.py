"""Every language catalog says everything English says, in the same placeholders, and nothing else."""

import json
import re
from typing import TYPE_CHECKING, cast

import pytest

from soundtouch_zonemaster.adapters.web.static import STATIC_ROOT
from soundtouch_zonemaster.domain.browse import SpeakerRefusal
from soundtouch_zonemaster.domain.favourites import FavouriteRefusal

if TYPE_CHECKING:
    from pathlib import Path

CATALOGS = sorted((STATIC_ROOT / "i18n").glob("*.json"))
_PLACEHOLDER = re.compile(r"\{[a-z_]+\}")
# The quotes Russian writes; every other catalog keeps to ASCII punctuation.
_GUILLEMETS = "\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}"
# Every refusal the guard and the routes can answer, read off their source: a code added there
# without its error.<code> text fails here, not as a raw code on somebody's screen.
_CODE_IN_SOURCE = re.compile(r"""\b(?:_error|_refuse)\((?:send, )?\d+, "([a-z_]+)\"""")
_REFUSAL_CODES = frozenset(
    {
        "forbidden",
        "misdirected",
        "not_found",
        "refused",
        "timeout",
        "too_large",
        "busy",
        "unavailable",
        "full",
        "not_on_the_shelf",
        "no_such_number",
        "nobody",
        "no_such_speaker",
        "protected",
        "off",
        "unknown",
    }
)


def _read(path: Path) -> dict[str, str]:
    """``path`` as a catalog: a JSON object of text to text, rebuilt so pyright knows both types."""
    data: object = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path.name} is not a JSON object"
    catalog: dict[str, str] = {}
    for key, value in cast("dict[object, object]", data).items():
        assert isinstance(key, str), f"{path.name}: the key {key!r} is not text"
        assert isinstance(value, str), f"{path.name}: {key} is not text"
        catalog[key] = value
    return catalog


def test_the_six_languages_ship() -> None:
    assert [path.stem for path in CATALOGS] == ["de", "en", "es", "fr", "it", "ru"]


@pytest.mark.parametrize("path", CATALOGS, ids=lambda path: path.stem)
def test_every_catalog_has_exactly_the_english_keys(path: Path) -> None:
    assert sorted(_read(path)) == sorted(_read(STATIC_ROOT / "i18n" / "en.json"))


@pytest.mark.parametrize("path", CATALOGS, ids=lambda path: path.stem)
def test_no_catalog_value_is_empty_and_placeholders_match_english(path: Path) -> None:
    english = _read(STATIC_ROOT / "i18n" / "en.json")
    for key, value in _read(path).items():
        assert value.strip(), f"{path.name}: {key} is empty"
        assert sorted(_PLACEHOLDER.findall(value)) == sorted(_PLACEHOLDER.findall(english[key])), f"{path.name}: {key}"


@pytest.mark.parametrize("path", CATALOGS, ids=lambda path: path.stem)
def test_every_catalog_names_itself_and_its_direction(path: Path) -> None:
    catalog = _read(path)
    assert catalog["meta.dir"] in {"ltr", "rtl"}
    assert catalog["meta.name"]


@pytest.mark.parametrize("path", CATALOGS, ids=lambda path: path.stem)
def test_no_catalog_uses_typographic_punctuation(path: Path) -> None:
    """A no-break space or a curly quote is easy to paste in and impossible to see in a review."""
    for key, value in _read(path).items():
        odd = [f"U+{ord(char):04X}" for char in value if not (char.isascii() or char.isalpha() or char in _GUILLEMETS)]
        assert not odd, f"{path.name}: {key} holds {odd}"


def test_every_key_the_page_uses_is_in_english() -> None:
    used: set[str] = set()
    for script in (STATIC_ROOT / "js").rglob("*.js"):
        used |= set(re.findall(r"""\bt\(\s*["']([a-zA-Z0-9_.]+)["']""", script.read_text(encoding="utf-8")))
    assert used, "the scan found no t('...') call at all"
    assert used <= set(_read(STATIC_ROOT / "i18n" / "en.json"))


def test_every_refusal_the_page_can_get_has_its_text() -> None:
    web = STATIC_ROOT.parent
    codes = {
        code
        for name in ("guard.py", "app.py")
        for code in _CODE_IN_SOURCE.findall((web / name).read_text(encoding="utf-8"))
    }
    codes |= {refusal.value for refusal in FavouriteRefusal}
    codes |= {refusal.value for refusal in SpeakerRefusal}
    assert codes == _REFUSAL_CODES, "the refusal codes changed: update D13, the MID table and the catalogs"
    english = _read(STATIC_ROOT / "i18n" / "en.json")
    assert {f"error.{code}" for code in codes} <= set(english)
