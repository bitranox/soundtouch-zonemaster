"""The station library's rules, each on the smallest input that tells right from wrong.

``tools/stations_model.py`` is pure, so nothing here needs a network, a disk or a clock: every
test builds records and asks one rule a question whose answer differs between the rule and its
nearest wrong version (a ``>=`` that became ``>``, a tag compared before folding, a product that
rounds where a quotient does not).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from soundtouch_zonemaster.adapters.files.station_line import SLOT_IDS, StationRecord, Style, StyleTable
from soundtouch_zonemaster.domain.enums import Codec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_model import (
    NightReason,
    dedupe_key,
    keep_better,
    match_styles,
    meets_bitrate,
    on_world_shelves,
    qualifies,
    retire_due,
    safety_stop,
    source_codec,
    split_tags,
)

_ID = "d1a54d2e-623e-4970-ab11-35f7b56c5ec3"


def _record(**changes: object) -> StationRecord:
    fields: dict[str, object] = {
        "id": _ID,
        "name": "Example Jazz",
        "url": "http://stream.example.org/jazz",
        "codec": "mp3",
        "bitrate": 128,
        "country": "AT",
        "styles": ["21"],
        "votes": 120,
        "homepage": "",
        "favicon": "",
        "status": "active",
        "retired_at": None,
    }
    fields.update(changes)
    return StationRecord.model_validate(fields)


def _table(**slots: Style) -> StyleTable:
    return StyleTable(format=1, slots={slot: slots.get(f"s{slot}") for slot in SLOT_IDS})


def test_styles_match_by_tag_or_by_a_whole_word_in_the_name() -> None:
    table = _table(
        s11=Style(name="Rock", tags=("rock",), keywords=("rock",)),
        s12=Style(name="RnB", tags=("rnb",), keywords=("r&b",)),
        s13=Style(name="80s", tags=("80s",), keywords=("80s", "80er")),
    )
    assert match_styles(("rock",), "Station", table) == ("11",)
    assert match_styles((), "RADIO BOB! Rock", table) == ("11",)
    assert match_styles((), "Rockabilly Radio", table) == ()
    assert match_styles((), "Hot R&B Hits", table) == ("12",)
    assert match_styles((), "Antenne Bayern 80er", table) == ("13",)
    assert match_styles(("80s",), "Classic Rock Radio", table) == ("11", "13")


def test_tags_are_split_folded_and_stripped() -> None:
    assert split_tags(" Jazz,smooth jazz,, ROCK ") == ("jazz", "smooth jazz", "rock")


@pytest.mark.parametrize(
    ("raw", "codec"),
    [("MP3", Codec.MP3), ("mp3", Codec.MP3), ("AAC", Codec.AAC), ("AAC+", Codec.AAC), ("OGG", None), ("", None)],
)
def test_only_mp3_and_aac_are_the_house_s_codecs(raw: str, codec: Codec | None) -> None:
    assert source_codec(raw) is codec


def test_the_vote_floors_include_their_own_value() -> None:
    assert qualifies(5, country_floor=5)
    assert not qualifies(4, country_floor=5)
    assert on_world_shelves(50, world_floor=50)
    assert not on_world_shelves(49, world_floor=50)


def test_each_codec_has_its_own_bitrate_floor() -> None:
    floors = {"mp3_floor_kbps": 64, "aac_floor_kbps": 32}
    assert meets_bitrate(Codec.MP3, 64, **floors)
    assert not meets_bitrate(Codec.MP3, 63, **floors)
    assert meets_bitrate(Codec.AAC, 32, **floors)
    assert not meets_bitrate(Codec.AAC, 31, **floors)
    assert not meets_bitrate(Codec.AAC, 0, **floors)


def test_quality_words_do_not_make_a_second_programme() -> None:
    assert dedupe_key("ORF FM4 HQ") == dedupe_key("ORF - FM4") == "orf fm4"
    assert dedupe_key("SomaFM: Groove Salad (128k AAC)") == "somafm groove salad"
    assert dedupe_key("HQ") == ""
    assert dedupe_key("Radio Paradise") != dedupe_key("Radio Swiss Jazz")


def test_the_higher_bitrate_copy_stays_then_more_votes_then_the_lower_id() -> None:
    low = _record(id="00000000-0000-4000-8000-000000000002", bitrate=96, votes=900)
    high = _record(id="00000000-0000-4000-8000-000000000003", bitrate=320, votes=10)
    assert keep_better(low, high) is high
    assert keep_better(high, low) is high
    voted = _record(id="00000000-0000-4000-8000-000000000004", bitrate=96, votes=901)
    assert keep_better(low, voted) is voted
    twin = _record(id="00000000-0000-4000-8000-000000000001", bitrate=96, votes=900)
    assert keep_better(low, twin) is twin


def test_retirement_comes_on_the_seventh_failed_night() -> None:
    assert not retire_due(6, nights=7)
    assert retire_due(7, nights=7)


def test_the_safety_stop_allows_exactly_the_fraction_and_stops_above_it() -> None:
    assert not safety_stop(retiring=10, active_before=100, max_fraction=0.10)
    assert safety_stop(retiring=11, active_before=100, max_fraction=0.10)
    assert not safety_stop(retiring=5, active_before=0, max_fraction=0.10)


def test_the_safety_stop_does_not_round_a_count_at_the_fraction_into_a_stop() -> None:
    # 0.29 * 100 is 28.999999999999996 in binary floating point, so a multiplied threshold would
    # stop a night retiring exactly 29 of 100; the quotient 29 / 100 is exactly the configured 0.29.
    assert not safety_stop(retiring=29, active_before=100, max_fraction=0.29)


def test_every_reason_a_night_records_is_one_word_of_one_vocabulary() -> None:
    assert [reason.value for reason in NightReason] == [
        "ok",
        "refused",
        "timeout",
        "http_status",
        "protocol_error",
        "ended",
        "not_audio",
        "malformed",
        "hls",
        "codec",
        "bitrate",
        "votes",
        "country",
        "repeat",
        "private_address",
        "invalid_host",
        "unexpected",
        "not_in_source",
    ]
