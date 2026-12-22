"""House rules for the page's own files: no HTML injection sinks, no outside fetches, no private names."""

import re

import pytest

from soundtouch_zonemaster.adapters.web.static import STATIC_ROOT

_SINKS = re.compile(r"\b(innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval|Function)\b")
_OUTSIDE = re.compile(r"https?://", re.IGNORECASE)
# The page's CSP (default-src 'self', so style-src 'self') blocks every inline style: one written
# anyway renders unstyled and shows only in the browser console. Styles live in app.css, by class.
_INLINE_STYLE_JS = re.compile(
    r"""\bel\(\s*["'][\w-]+["']\s*,\s*\{[^}]*?["']?\bstyle["']?\s*:|setAttribute\(\s*["']style["']"""
)
_PLACE_CELL = re.compile(r"^\.at-([a-z-]+) \{\s*grid-area: (\d) / (\d);\s*\}", re.MULTILINE)
_INLINE_STYLE_HTML = re.compile(r"<style\b|\sstyle\s*=", re.IGNORECASE)


def test_no_script_writes_html_from_text() -> None:
    scripts = sorted((STATIC_ROOT / "js").rglob("*.js"))
    assert scripts, "no script was examined"
    found = {path.name: _SINKS.findall(path.read_text(encoding="utf-8")) for path in scripts}
    assert {name: hits for name, hits in found.items() if hits} == {}


def test_the_page_fetches_nothing_from_outside() -> None:
    files = [p for p in STATIC_ROOT.rglob("*") if p.suffix in {".html", ".css", ".js"}]
    assert files
    assert {p.name for p in files if _OUTSIDE.search(p.read_text(encoding="utf-8"))} == set()


def test_no_inline_style_the_csp_would_block() -> None:
    scripts = sorted((STATIC_ROOT / "js").rglob("*.js"))
    pages = sorted(STATIC_ROOT.rglob("*.html"))
    assert scripts, "no script was examined"
    assert pages, "no page was examined"
    found = [p.name for p in scripts if _INLINE_STYLE_JS.search(p.read_text(encoding="utf-8"))]
    found += [p.name for p in pages if _INLINE_STYLE_HTML.search(p.read_text(encoding="utf-8"))]
    assert found == []


def test_every_place_of_the_room_plan_has_a_cell_of_its_own() -> None:
    """Left is drawn left in every layout, and in a language read from right to left too."""
    css = (STATIC_ROOT / "app.css").read_text(encoding="utf-8")
    cells = {name: (int(row), int(column)) for name, row, column in _PLACE_CELL.findall(css)}
    assert cells == {
        "left": (1, 1),
        "centre": (1, 2),
        "right": (1, 3),
        "bass": (2, 2),
        "side-left": (3, 1),
        "seat": (3, 2),
        "side-right": (3, 3),
        "back-left": (4, 1),
        "back-centre": (4, 2),
        "back-right": (4, 3),
    }
    plan = re.search(r"^\.room-plan \{([^}]*)\}", css, re.MULTILINE)
    assert plan is not None
    assert "direction: ltr;" in plan[1]


@pytest.mark.parametrize(
    ("text", "inline"),
    [
        ('el("div", { class: "card", style: "color: red" })', True),
        ("el('p', { 'style': 'x' }, 'text')", True),
        ('node.setAttribute("style", "x")', True),
        ('el("div", { class: "styled" })', False),
        ('el("p", {}, "style: none")', False),
        ("node.style.setProperty('--w', '3px')", False),
    ],
)
def test_the_inline_style_rule_tells_a_style_from_a_word(text: str, inline: bool) -> None:
    assert bool(_INLINE_STYLE_JS.search(text)) is inline
