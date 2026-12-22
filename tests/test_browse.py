"""What the page shows of the library, as plain records: the search fold and the shelf filter."""

import pytest

from soundtouch_zonemaster.domain.browse import (
    MAX_QUERY_CHARS,
    BoxReading,
    PlayAnswer,
    PlayOutcome,
    ShelfFilter,
    SpeakerLine,
    SpeakerPower,
    SpeakerState,
    WaitReason,
    fold,
    power_of,
    query_or_refuse,
    speaker_lines,
)
from soundtouch_zonemaster.domain.library import Shelf, ShelfKind


def _text(*code_points: int) -> str:
    """Non-ASCII test text built from code points, so this file stays ASCII."""
    return "".join(chr(code_point) for code_point in code_points)


SHARP_S = _text(0xDF)
O_UMLAUT = _text(0xD6)
RADIO_CYRILLIC = _text(0x420, 0x430, 0x434, 0x438, 0x43E)
RADIO_FULLWIDTH = _text(0xFF32, 0xFF41, 0xFF44, 0xFF49, 0xFF4F)


@pytest.mark.parametrize(
    ("name", "query"),
    [
        ("Radio Wien", "radio wien"),
        ("STRASSENBAHN FM", f"stra{SHARP_S}enbahn"),
        (f"{O_UMLAUT}sterreich 1", "osterreich"),
        (f"{RADIO_CYRILLIC} 1", RADIO_CYRILLIC.lower()),
        (RADIO_FULLWIDTH, "radio"),
    ],
)
def test_search_folds_case_accents_and_width_in_every_script(name: str, query: str) -> None:
    assert query_or_refuse(query) in fold(name)


def test_an_ascii_name_folds_to_its_lower_case() -> None:
    assert fold("FM4 Wien") == "fm4 wien"


def test_an_empty_query_after_trimming_folds_to_nothing() -> None:
    assert query_or_refuse("   ") == ""


def test_a_query_over_64_characters_is_refused() -> None:
    assert query_or_refuse("x" * MAX_QUERY_CHARS) == "x" * MAX_QUERY_CHARS
    with pytest.raises(ValueError, match="at most 64"):
        query_or_refuse("x" * (MAX_QUERY_CHARS + 1))


def test_a_query_with_a_control_character_is_refused() -> None:
    with pytest.raises(ValueError, match="control"):
        query_or_refuse("radio" + chr(0))


@pytest.mark.parametrize(
    ("only", "shelf", "fits"),
    [
        (ShelfFilter(), Shelf(kind=ShelfKind.STYLE, key="11"), True),
        (ShelfFilter(country="AT"), Shelf(kind=ShelfKind.STYLE, key="11"), True),
        (ShelfFilter(country="AT"), Shelf(kind=ShelfKind.COUNTRY, key="11"), False),
        (ShelfFilter(style="12"), Shelf(kind=ShelfKind.COUNTRY, key="11"), True),
        (ShelfFilter(style="12"), Shelf(kind=ShelfKind.STYLE, key="11"), False),
    ],
)
def test_a_style_shelf_filters_by_country_and_a_country_shelf_by_style(
    only: ShelfFilter, shelf: Shelf, fits: bool
) -> None:
    assert only.fits(shelf) is fits


@pytest.mark.parametrize(("country", "style"), [("at", None), ("AUT", None), (None, "17"), (None, "1"), ("AT", "11")])
def test_a_filter_that_is_no_filter_is_refused(country: str | None, style: str | None) -> None:
    with pytest.raises(ValueError, match="filter"):
        ShelfFilter(country=country, style=style)


def test_each_speaker_reads_as_in_multiroom_on_its_own_or_not_in_multiroom() -> None:
    boxes = {
        "AABBCC0000A1": BoxReading(name="Room2", power=SpeakerPower.ON, volume=30),
        "AABBCC0000A2": BoxReading(name="Room1", power=SpeakerPower.STANDBY, volume=None),
        "AABBCC0000A3": BoxReading(name="Room3", power=SpeakerPower.UNKNOWN, volume=None, protected=True),
    }
    lines = speaker_lines(boxes, joined={"AABBCC0000A1"}, out_of_multiroom={"AABBCC0000A3"})
    assert lines == (
        SpeakerLine(
            device_id="AABBCC0000A2",
            name="Room1",
            state=SpeakerState.NOT_IN_MULTIROOM,
            power=SpeakerPower.STANDBY,
            volume=None,
            protected=False,
        ),
        SpeakerLine(
            device_id="AABBCC0000A1",
            name="Room2",
            state=SpeakerState.IN_MULTIROOM,
            power=SpeakerPower.ON,
            volume=30,
            protected=False,
        ),
        SpeakerLine(
            device_id="AABBCC0000A3",
            name="Room3",
            state=SpeakerState.ON_ITS_OWN,
            power=SpeakerPower.UNKNOWN,
            volume=None,
            protected=True,
        ),
    )


@pytest.mark.parametrize(
    ("source", "power"),
    [
        (None, SpeakerPower.UNKNOWN),
        ("STANDBY", SpeakerPower.STANDBY),
        ("LOCAL_INTERNET_RADIO", SpeakerPower.ON),
        ("AUX", SpeakerPower.ON),
    ],
)
def test_a_box_is_on_by_any_source_but_standby_and_unknown_until_it_names_one(
    source: str | None, power: SpeakerPower
) -> None:
    assert power_of(source) is power


@pytest.mark.parametrize("outcome", [outcome for outcome in PlayOutcome if outcome is not PlayOutcome.WAITING])
def test_a_play_answer_that_is_not_waiting_carries_no_reason_to_wait(outcome: PlayOutcome) -> None:
    with pytest.raises(ValueError, match="only a waiting answer says why"):
        PlayAnswer(outcome=outcome, number="12", name="Twelve", waiting_for=WaitReason.NO_SPEAKER)
    assert PlayAnswer(outcome=outcome, number="12", name="Twelve").waiting_for is None


def test_a_waiting_play_answer_says_why() -> None:
    with pytest.raises(ValueError, match="a waiting answer says why"):
        PlayAnswer(outcome=PlayOutcome.WAITING, number="12", name="Twelve")
    answer = PlayAnswer(outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.ZONE_PORT_HELD)
    assert answer.waiting_for is WaitReason.ZONE_PORT_HELD
