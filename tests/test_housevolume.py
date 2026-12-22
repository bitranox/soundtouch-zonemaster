"""The house-volume rule: which report is a step for the whole house, and how far each box goes.

Decided by the user 2026-09-24 (OPEN-WORK rank 191): a thumb at a box in the zone (held then, tapped
once since 2026-09-25), then volume. The remote cannot send two keys at once - measured the same
evening, the volume key never reached the box while the thumb was down - so the thumb opens a
window and the box's own volume REPORTS inside it are the steps. The other boxes move by the same
step, each from its own level, which keeps a quiet room quiet. The clock is passed in on every
call, so each edge of the window is asserted exactly.
"""

import pytest

from soundtouch_zonemaster.domain.housevolume import (
    MAX_VOLUME,
    OPEN_S,
    OWN_REPORT_S,
    RENEW_S,
    HouseVolume,
    kept_of,
    mean_level,
    owe,
    stepped,
)

ROOM1, ROOM4, ROOM2 = "AABBCC0000A1", "AABBCC0000A2", "AABBCC0000A4"


def test_a_step_moves_a_level_by_that_much() -> None:
    assert stepped(24, +5) == 29
    assert stepped(24, -10) == 14


def test_a_step_stops_at_zero_and_at_the_top() -> None:
    assert stepped(3, -5) == 0
    assert stepped(98, +5) == MAX_VOLUME


def test_the_mean_level_is_rounded_and_there_is_none_for_no_box() -> None:
    assert mean_level([]) is None
    assert mean_level([30, 19]) == 25
    assert mean_level([30, 20, 20]) == 23
    assert mean_level([0]) == 0


def test_a_report_with_no_window_open_is_no_step() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)

    assert house.reported(ROOM1, 12, at=1.0) is None


def test_a_report_inside_the_window_is_the_difference_from_the_last_one() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)
    house.open(ROOM1, at=10.0)

    assert house.reported(ROOM1, 12, at=10.5) == +1
    assert house.reported(ROOM1, 14, at=10.8) == +2


def test_a_first_report_from_a_box_never_heard_is_remembered_but_is_no_step() -> None:
    """Nothing to take the difference from: the level is written down and the next one counts."""
    house = HouseVolume()
    house.open(ROOM1, at=0.0)

    assert house.reported(ROOM1, 12, at=0.5) is None
    assert house.level_of(ROOM1) == 12
    assert house.reported(ROOM1, 13, at=0.8) == +1


def test_a_level_we_wrote_is_the_one_the_next_report_is_measured_from() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 30, at=0.0)
    house.wrote(ROOM1, 28)
    assert house.level_of(ROOM1) == 28
    house.open(ROOM1, at=1.0)

    assert house.reported(ROOM1, 28, at=1.1) is None, "the report of our own write"
    assert house.reported(ROOM1, 29, at=1.5) == +1


def _written(house: HouseVolume, *levels: int) -> None:
    """Each level written to Room1 and taken by it, from zero on and a tenth of a second apart."""
    for n, level in enumerate(levels):
        house.writing(ROOM1, level, at=n / 10)
        house.wrote(ROOM1, level)


def test_a_late_report_of_an_earlier_write_changes_nothing_and_is_no_step() -> None:
    house = HouseVolume()
    _written(house, 22, 24)
    house.open(ROOM1, at=0.1)

    assert house.reported(ROOM1, 22, at=0.3) is None
    assert house.level_of(ROOM1) == 24, "the box is on its way to the newest level we wrote"


def test_an_earlier_level_set_by_hand_counts_once_the_newest_write_is_reported() -> None:
    house = HouseVolume()
    _written(house, 22, 24)
    house.reported(ROOM1, 22, at=0.3)
    house.reported(ROOM1, 24, at=0.4)
    house.open(ROOM1, at=0.4)

    assert house.reported(ROOM1, 22, at=0.5) == -2
    assert house.level_of(ROOM1) == 22


def test_an_earlier_level_set_by_hand_counts_once_our_last_write_is_old() -> None:
    """The newest write was never reported: what we wrote before it may not be remembered for ever."""
    house = HouseVolume()
    _written(house, 22, 24)

    house.reported(ROOM1, 22, at=0.1 + OWN_REPORT_S)
    assert house.level_of(ROOM1) == 24, "still taken for our own"
    house.reported(ROOM1, 22, at=0.1 + OWN_REPORT_S + 0.01)
    assert house.level_of(ROOM1) == 22


def test_up_and_back_again_is_followed_write_by_write() -> None:
    """22, 24, 22: the first report of 22 is not that of the newest write, so 24 is still ours."""
    house = HouseVolume()
    _written(house, 22, 24, 22)

    for level in (22, 24, 22):
        assert house.reported(ROOM1, level, at=0.5) is None
        assert house.level_of(ROOM1) == 22


def test_a_hand_between_two_writes_is_a_step_and_the_write_after_it_is_not() -> None:
    house = HouseVolume()
    _written(house, 22, 24)
    house.open(ROOM1, at=0.2)

    assert house.reported(ROOM1, 30, at=0.3) == +6
    assert house.reported(ROOM1, 24, at=0.4) is None, "our own write, which the box took after the hand"
    assert house.level_of(ROOM1) == 24


def test_a_report_that_comes_before_the_write_has_returned_is_our_own() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 20, at=0.0)
    house.open(ROOM1, at=0.0)
    house.writing(ROOM1, 22, at=0.1)

    assert house.reported(ROOM1, 22, at=0.2) is None
    assert house.level_of(ROOM1) == 22


def test_the_writes_to_one_box_say_nothing_about_the_reports_of_another() -> None:
    house = HouseVolume()
    _written(house, 22, 24)
    house.reported(ROOM4, 22, at=0.3)

    assert house.level_of(ROOM4) == 22


def test_the_window_closes_when_nothing_arrives_in_time() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)
    house.open(ROOM1, at=10.0)

    assert house.reported(ROOM1, 12, at=10.0 + OPEN_S + 0.01) is None


def test_every_report_keeps_the_window_open_for_the_next_one() -> None:
    """A held volume key ramps about every 300 ms and a person tapping pauses to listen."""
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)
    house.open(ROOM1, at=10.0)
    first = 10.0 + OPEN_S - 0.1

    assert house.reported(ROOM1, 12, at=first) == +1
    assert house.reported(ROOM1, 13, at=first + RENEW_S - 0.1) == +1
    assert house.reported(ROOM1, 14, at=first + 2 * RENEW_S) is None


def test_only_the_box_that_opened_the_window_steps_the_house() -> None:
    """The other boxes' reports are our own writes coming back, and must never step again."""
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)
    house.reported(ROOM4, 20, at=0.0)
    house.open(ROOM1, at=10.0)

    assert house.reported(ROOM4, 21, at=10.5) is None
    assert house.level_of(ROOM4) == 21


def test_a_closed_window_steps_nothing_although_its_time_is_not_up() -> None:
    """A double tap began as a single tap, which opened the window: the second tap closes it again,
    so a volume change right after a rotation change is that room's own."""
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)
    house.open(ROOM1, at=10.0)
    house.close(ROOM1)

    assert house.reported(ROOM1, 12, at=10.5) is None


def test_closing_a_window_that_is_not_open_is_not_an_error() -> None:
    house = HouseVolume()
    house.close(ROOM1)
    house.reported(ROOM1, 11, at=0.0)

    assert house.reported(ROOM1, 12, at=0.5) is None


def test_a_level_from_before_the_channel_was_lost_is_not_known_any_more() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 40, at=0.0)
    house.channel_lost(ROOM1)
    assert house.level_of(ROOM1) is None, "a hand may have turned it, and nobody would have heard"

    house.channel_open(ROOM1)
    assert house.level_of(ROOM1) is None, "and an open channel does not say what it missed"

    house.open(ROOM1, at=10.0)
    assert house.reported(ROOM1, 12, at=10.5) is None, "nothing to measure the first report from"
    assert house.reported(ROOM1, 14, at=11.0) == +2


@pytest.mark.parametrize(
    "heard", ["all the while", "not when it was sent", "not when it was answered", "not between", "at no time"]
)
def test_a_level_we_set_is_known_only_when_the_box_was_heard_all_the_while(heard: str) -> None:
    house = HouseVolume()
    house.channel_open(ROOM1)
    if heard in {"not when it was sent", "at no time"}:
        house.channel_lost(ROOM1)
    house.writing(ROOM1, 30, at=1.0)
    if heard == "not when it was sent":
        house.channel_open(ROOM1)
    if heard in {"not when it was answered", "not between"}:
        house.channel_lost(ROOM1)
    if heard == "not between":
        house.channel_open(ROOM1)
    house.wrote(ROOM1, 30)

    assert house.level_of(ROOM1) == (30 if heard == "all the while" else None)


def test_a_report_of_the_same_level_is_no_step() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 11, at=0.0)
    house.open(ROOM1, at=10.0)

    assert house.reported(ROOM1, 11, at=10.5) is None


@pytest.mark.parametrize(
    ("owed", "then", "now", "kept"),
    [
        (64, {ROOM4: 24}, {ROOM4: 17}, 0),  # the night of 2026-12-22: up with the house, down again alone
        (10, {ROOM4: 20}, {ROOM4: 30}, 10),
        (10, {ROOM4: 20}, {ROOM4: 25}, 5),
        (10, {ROOM4: 20}, {ROOM4: 60}, 10),  # turned further up alone: that is its own room
        (-10, {ROOM4: 20}, {ROOM4: 10}, -10),
        (-10, {ROOM4: 20}, {ROOM4: 16}, -4),
        (-10, {ROOM4: 20}, {ROOM4: 28}, 0),
        (10, {ROOM4: 20, ROOM2: 30}, {ROOM4: 15, ROOM2: 38}, 8),  # the one that kept the most decides
        (-10, {ROOM4: 20, ROOM2: 30}, {ROOM4: 25, ROOM2: 23}, -7),
        (10, {ROOM4: 20, ROOM2: 30}, {ROOM2: 33}, 3),  # one nobody can hear any more says nothing
        (10, {ROOM4: 20}, {}, 10),
        (10, {}, {}, 10),
    ],
)
def test_a_box_takes_no_more_of_what_it_missed_than_the_others_kept(
    owed: int, then: dict[str, int], now: dict[str, int], kept: int
) -> None:
    assert kept_of(owed, then=then, now=now) == kept


def test_a_box_that_is_off_is_owed_every_step_it_missed() -> None:
    owed = owe({}, [ROOM4, ROOM2], +5)
    owed = owe(owed, [ROOM4], -10)

    assert owed == {ROOM4: -5, ROOM2: +5}


def test_steps_that_cancel_out_owe_nothing() -> None:
    assert owe(owe({}, [ROOM4], +5), [ROOM4], -5) == {}


def _muted_by_us() -> HouseVolume:
    """Room1 was at 30, was taken to zero at second 10, and has said so."""
    house = HouseVolume()
    house.reported(ROOM1, 30, at=1.0)
    house.writing(ROOM1, 0, at=10.0)
    house.wrote(ROOM1, 0)
    house.reported(ROOM1, 0, at=10.25)
    return house


def test_a_box_at_our_zero_that_reports_a_level_was_turned_by_hand() -> None:
    assert _muted_by_us().turned_by_hand(ROOM1, 2, at=10.3)


def test_our_own_mute_is_never_a_hand_however_late_it_is_reported() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 30, at=1.0)
    house.writing(ROOM1, 0, at=10.0)
    assert not house.turned_by_hand(ROOM1, 0, at=10.25)
    assert not house.turned_by_hand(ROOM1, 0, at=10.0 + OWN_REPORT_S + 5.0)


def test_nothing_is_a_hand_until_the_box_has_reported_our_last_write() -> None:
    """A box reports in order, so what comes before our zero happened before it."""
    house = HouseVolume()
    house.reported(ROOM1, 30, at=1.0)
    house.writing(ROOM1, 17, at=9.9)
    house.writing(ROOM1, 0, at=10.0)
    house.wrote(ROOM1, 0)
    assert not house.turned_by_hand(ROOM1, 17, at=10.1), "an earlier write of ours"
    assert not house.turned_by_hand(ROOM1, 33, at=10.1), "a hand from before our zero"


def test_a_write_whose_report_never_comes_hides_a_hand_for_a_second_only() -> None:
    house = HouseVolume()
    house.writing(ROOM1, 0, at=10.0)
    house.wrote(ROOM1, 0)
    assert not house.turned_by_hand(ROOM1, 2, at=10.0 + OWN_REPORT_S)
    assert house.turned_by_hand(ROOM1, 2, at=10.0 + OWN_REPORT_S + 0.01)


def test_a_box_that_says_again_what_it_is_at_was_not_turned() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 30, at=1.0)
    assert not house.turned_by_hand(ROOM1, 30, at=2.0)
    assert house.turned_by_hand(ROOM1, 31, at=2.0)


def test_a_hand_at_a_box_whose_level_nobody_knows_counts() -> None:
    house = _muted_by_us()
    house.channel_lost(ROOM1)
    house.channel_open(ROOM1)
    assert house.turned_by_hand(ROOM1, 2, at=20.0)


def _put_back_at_32() -> HouseVolume:
    """Room1 was at our zero, a hand took it to 2, and 32 is on its way to it, unreported."""
    house = _muted_by_us()
    house.reported(ROOM1, 2, at=11.0)
    house.writing(ROOM1, 32, at=11.1)
    return house


@pytest.mark.parametrize("answered", [False, True])
def test_a_press_our_write_went_over_is_measured_from_the_press_before_it(answered: bool) -> None:
    house = _put_back_at_32()
    if answered:
        house.wrote(ROOM1, 32)
    assert house.turned_by(ROOM1, 4, at=11.2) == 2
    house.reported(ROOM1, 4, at=11.2)
    assert house.turned_by(ROOM1, 6, at=11.3) == 2
    assert house.level_of(ROOM1) == (32 if answered else 4)


def test_a_press_after_our_write_is_measured_from_it_even_before_the_box_has_named_it() -> None:
    assert _put_back_at_32().turned_by(ROOM1, 34, at=11.2) == 2


def test_the_report_of_our_own_write_is_no_turn() -> None:
    assert _put_back_at_32().turned_by(ROOM1, 32, at=11.2) == 0


def test_a_press_our_write_went_over_steps_the_house_by_that_press() -> None:
    house = _put_back_at_32()
    house.wrote(ROOM1, 32)
    house.open(ROOM1, at=11.1)
    assert house.reported(ROOM1, 4, at=11.2) == 2
    assert house.reported(ROOM1, 32, at=11.3) is None
    assert house.reported(ROOM1, 34, at=11.4) == 2


def test_a_turn_of_a_box_whose_level_nobody_knows_has_no_length() -> None:
    assert HouseVolume().turned_by(ROOM1, 4, at=1.0) is None


def test_what_a_box_said_before_its_channel_was_lost_is_no_starting_point() -> None:
    house = HouseVolume()
    house.reported(ROOM1, 30, at=1.0)
    house.channel_lost(ROOM1)
    house.channel_open(ROOM1)
    house.writing(ROOM1, 40, at=2.0)
    assert house.turned_by(ROOM1, 31, at=2.1) is None


def test_our_write_is_out_until_the_box_reports_it_or_a_second_has_gone() -> None:
    house = _put_back_at_32()
    assert house.write_is_out(ROOM1, at=11.2)
    assert not house.write_is_out(ROOM1, at=11.1 + OWN_REPORT_S + 0.01)
    house.reported(ROOM1, 32, at=11.3)
    assert not house.write_is_out(ROOM1, at=11.4)


def test_an_answer_that_comes_after_the_report_takes_no_press_back() -> None:
    house = _put_back_at_32()
    house.reported(ROOM1, 32, at=11.2)
    house.reported(ROOM1, 34, at=11.3)
    house.wrote(ROOM1, 32)
    assert house.level_of(ROOM1) == 34
