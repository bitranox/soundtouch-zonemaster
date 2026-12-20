"""The README is also the PyPI long description, and PyPI resolves no relative link.

So every link to a file of the repository names it by its full GitHub address, a page by its
``blob`` address and a picture by its ``raw`` one (a ``blob`` address is a web page, which PyPI
cannot show as an image), and each one names a file the repository has.
"""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_PAGE_URL = "https://github.com/bitranox/soundtouch-zonemaster/blob/main/"
_PICTURE_URL = "https://raw.githubusercontent.com/bitranox/soundtouch-zonemaster/main/"
_LINK = re.compile(r"(!?)\[[^\]]*\]\(([^)\s]+)\)")
_TARGET = re.compile(r"\]\(([^)\s]+)\)")
"""Any link target, also of a link whose text is itself a picture (a badge): ``[![..](..)](target)``."""


def _links() -> list[tuple[bool, str]]:
    """Every markdown link of the README: (is a picture, target)."""
    text = (_ROOT / "README.md").read_text(encoding="utf-8")
    return [(bang == "!", target) for bang, target in _LINK.findall(text)]


def _repo_file(target: str, prefix: str) -> str:
    return target.removeprefix(prefix).partition("#")[0]


def test_the_readme_links_no_file_by_a_relative_path() -> None:
    targets = _TARGET.findall((_ROOT / "README.md").read_text(encoding="utf-8"))
    relative = [target for target in targets if not target.startswith(("https://", "http://", "#"))]
    assert relative == [], "PyPI shows the README as the long description and resolves no relative link"


def test_every_page_the_readme_links_is_a_file_of_the_repository() -> None:
    targets = _TARGET.findall((_ROOT / "README.md").read_text(encoding="utf-8"))
    pages = [_repo_file(target, _PAGE_URL) for target in targets if target.startswith(_PAGE_URL)]
    assert len(pages) >= 10, "the README links the guide pages, the changelog and the licence"
    assert [name for name in pages if not (_ROOT / name).is_file()] == []


def test_every_picture_of_the_readme_is_served_raw_and_is_a_file_of_the_repository() -> None:
    pictures = [target for picture, target in _links() if picture and "/actions/workflows/" not in target]
    assert pictures, "the README shows the web page on a phone"
    assert [target for target in pictures if not target.startswith(_PICTURE_URL)] == []
    assert [target for target in pictures if not (_ROOT / _repo_file(target, _PICTURE_URL)).is_file()] == []
