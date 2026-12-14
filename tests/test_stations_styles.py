"""The style table the first night starts from: ``tools/stations_styles.json``.

The data repo's ``styles.json`` is the table of record once it exists (its slots are never
renumbered, renamed or deleted), and the curator copies this seed there on the first night only.
So what is checked here is the seed's shape: it loads, the popular styles hold the low slots in
order, six slots are left free, and no tag is claimed by two styles (a synonym belongs to one shelf;
a station still reaches two shelves through two different tags).
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from soundtouch_zonemaster.adapters.files.station_line import SLOT_IDS, STYLES_FORMAT, StyleTable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_model import match_styles

SEED = Path(__file__).resolve().parents[1] / "tools" / "stations_styles.json"


def _seed() -> StyleTable:
    return StyleTable.model_validate_json(SEED.read_text(encoding="utf-8"))


def test_the_seed_fills_thirty_slots_in_order_and_leaves_the_last_row_free() -> None:
    table = _seed()
    filled = [slot for slot, _ in table.filled()]
    assert filled == list(SLOT_IDS[:30])
    assert [slot for slot in SLOT_IDS if table.slots[slot] is None] == ["61", "62", "63", "64", "65", "66"]


def test_the_most_popular_styles_hold_the_first_slots() -> None:
    names = [style.name for _, style in _seed().filled()]
    assert names[:6] == ["Pop", "Rock", "Dance", "Hits", "Oldies", "Classical"]
    assert names[-1] == "Hip Hop"


def test_no_tag_belongs_to_two_styles() -> None:
    counts = Counter(tag for _, style in _seed().filled() for tag in style.tags)
    assert [tag for tag, n in counts.items() if n > 1] == []


def test_synonyms_reach_one_shelf() -> None:
    table = _seed()
    hip_hop = next(slot for slot, style in table.filled() if style.name == "Hip Hop")
    for tag in ("hip hop", "hiphop", "hip-hop", "rap", "deutschrap"):
        assert match_styles((tag,), "Station", table) == (hip_hop,)
    hits = next(slot for slot, style in table.filled() if style.name == "Hits")
    assert match_styles(("top 40",), "Station", table) == (hits,)
    assert match_styles(("top40",), "Station", table) == (hits,)


def test_the_seed_names_the_format_it_is_written_in() -> None:
    assert json.loads(SEED.read_text(encoding="utf-8"))["format"] == STYLES_FORMAT == 1
