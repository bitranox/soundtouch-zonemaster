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
    MissedSteps,
    mean_level,
    owe,
    stepped,
)

ROOM1, ROOM4, ROOM2, ROOM5 = "AABBCC0000A1", "AABBCC0000A2", "AABBCC0000A4", "AABBCC0000A5"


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
    missed = MissedSteps()
    missed.stepped(
        owed, missed_by=[ROOM1], owed={}, before=then, after={box: level + owed for box, level in then.items()}
    )

    assert missed.kept(ROOM1, owed={ROOM1: owed}, levels=now) == kept


@pytest.mark.parametrize(
    ("before", "step", "after", "alone", "kept"),
    [
        (5, -10, 0, 0, -10),
        (95, +10, 100, 0, 10),
        (5, -10, 0, +3, -7),  # turned up by three on its own: three of the ten are taken back
        (95, +10, 100, -4, 6),
        (40, +10, 50, -10, 0),
    ],
)
def test_the_end_of_the_scale_takes_no_step_back_and_a_hand_does(
    before: int, step: int, after: int, alone: int, kept: int
) -> None:
    missed = MissedSteps()
    missed.stepped(step, missed_by=[ROOM2], owed={}, before={ROOM1: before}, after={ROOM1: after})

    assert missed.kept(ROOM2, owed={ROOM2: step}, levels={ROOM1: after + alone}) == kept


def test_steps_cut_off_and_steps_back_add_up_like_the_ones_that_are_owed() -> None:
    """Down ten from 5, up four: six are owed, and nobody turned the box that heard them."""
    missed = MissedSteps()
    missed.stepped(-10, missed_by=[ROOM2], owed={}, before={ROOM1: 5}, after={ROOM1: 0})
    missed.stepped(+4, missed_by=[ROOM2], owed={ROOM2: -10}, before={ROOM1: 0}, after={ROOM1: 4})

    assert missed.kept(ROOM2, owed={ROOM2: -6}, levels={ROOM1: 4}) == -6


def test_a_box_that_went_off_stands_where_it_will_once_it_has_joined() -> None:
    """Room 1 heard the first five and went off; room 4 heard the twenty after that."""
    missed = MissedSteps()
    missed.stepped(+5, missed_by=[ROOM2], owed={}, before={ROOM1: 30}, after={ROOM1: 35})
    owed = {ROOM2: 5}
    missed.stepped(+20, missed_by=[ROOM1, ROOM2], owed=owed, before={ROOM1: 35, ROOM4: 50}, after={ROOM4: 70})
    owed = {ROOM1: 20, ROOM2: 25}
    assert missed.kept(ROOM2, owed=owed, levels={ROOM1: 35, ROOM4: 70}) == 25
    assert missed.kept(ROOM2, owed=owed, levels={ROOM1: 35, ROOM4: 50}) == 5, "room 4 turned back on its own"
    assert missed.kept(ROOM2, owed=owed, levels={ROOM1: 35}) == 25, "room 1 will take its twenty"

    missed.joined(ROOM1, 55, owed=owed, levels={ROOM1: 35, ROOM4: 70})
    assert missed.kept(ROOM2, owed={ROOM2: 25}, levels={ROOM1: 55, ROOM4: 50}) == 25, "room 1 took them and kept them"
    assert missed.kept(ROOM2, owed={ROOM2: 25}, levels={ROOM1: 30, ROOM4: 50}) == 5, "and was turned back too"


def test_a_box_that_joins_cut_off_at_the_top_took_nothing_back() -> None:
    missed = MissedSteps()
    missed.stepped(+5, missed_by=[ROOM2], owed={}, before={ROOM1: 90}, after={ROOM1: 95})
    levels = {ROOM1: 95, ROOM4: 50}
    missed.stepped(+20, missed_by=[ROOM1, ROOM2], owed={ROOM2: 5}, before=levels, after={ROOM4: 70})
    missed.joined(ROOM1, 100, owed={ROOM1: 20, ROOM2: 25}, levels={ROOM1: 95, ROOM4: 70})

    assert missed.kept(ROOM2, owed={ROOM2: 25}, levels={ROOM1: 100}) == 25


def test_a_box_that_joins_counts_as_having_kept_what_was_kept_so_far() -> None:
    """Up by 73 and the one box that heard it back down by 71: the next box takes two of them."""
    missed = MissedSteps()
    missed.stepped(+73, missed_by=[ROOM2], owed={}, before={ROOM1: 20}, after={ROOM1: 93})
    missed.joined(ROOM4, 42, owed={ROOM2: 73, ROOM4: 73}, levels={ROOM1: 22, ROOM4: 40})

    assert missed.kept(ROOM2, owed={ROOM2: 73}, levels={ROOM4: 42}) == 2


def test_a_box_first_heard_at_a_later_step_is_compared_from_that_step_on() -> None:
    """One is owed from before a restart, and the box that hears the next ten joined without a level."""
    missed = MissedSteps()
    missed.stepped(+10, missed_by=[ROOM2], owed={ROOM2: 1}, before={ROOM1: 31}, after={ROOM1: 41})

    assert missed.kept(ROOM2, owed={ROOM2: 11}, levels={ROOM1: 41}) == 11
    assert missed.kept(ROOM2, owed={ROOM2: 11}, levels={ROOM1: 31}) == 1


def test_two_boxes_that_heard_each_other_s_steps_are_not_asked_in_a_circle() -> None:
    """Room 2 could not take what it was owed at its join, so it is owed still while it hears a step."""
    missed = MissedSteps()
    missed.stepped(+5, missed_by=[ROOM2], owed={}, before={ROOM1: 30}, after={ROOM1: 35})
    missed.stepped(+5, missed_by=[ROOM1], owed={ROOM2: 5}, before={ROOM1: 35, ROOM2: 20}, after={ROOM2: 25})

    assert missed.kept(ROOM2, owed={ROOM1: 5, ROOM2: 5}, levels={ROOM1: 35, ROOM2: 25}) == 5


class _House:
    """A house of boxes, moved the way the service moves them: room 2 is the one that is off at first."""

    def __init__(self, **levels: int) -> None:
        self.levels = {ROOM1: 30, ROOM4: 50, ROOM2: 40} | levels
        self.on = {ROOM1}
        self.owed: dict[str, int] = {}
        self.missed = MissedSteps()

    def house(self, step: int) -> None:
        """A step from the page: every box that is on moves, and the others are owed it."""
        before = dict(self.levels)
        for box in self.on:
            self.levels[box] = stepped(self.levels[box], step)
        after = {box: self.levels[box] for box in self.on}
        off = [box for box in self.levels if box not in self.on]
        self.missed.stepped(step, missed_by=off, owed=self.owed, before=before, after=after)
        self.owed = owe(self.owed, off, step)

    def alone(self, step: int, box: str = ROOM1) -> None:
        self.levels[box] = stepped(self.levels[box], step)

    def joins(self, box: str) -> int:
        kept = self.missed.kept(box, owed=self.owed, levels=self.levels)
        level = stepped(self.levels[box], kept)
        self.missed.joined(box, level, owed=self.owed, levels=self.levels)
        self.owed.pop(box, None)
        self.levels[box] = level
        self.on.add(box)
        return level

    def goes_off(self, box: str) -> None:
        self.on.discard(box)

    def starts_again(self) -> None:
        """What the boxes that heard the steps kept of them is not in the saved state."""
        self.missed = MissedSteps()


@pytest.mark.parametrize(
    ("moves", "joins_at"),
    [
        # The first step was taken back by hand; the one the other way, after it, was not.
        (("house +20", "alone -20", "house -20"), 20),
        (("house +20", "alone -20", "house -30"), 10),
        (("house +20", "alone -20", "house -10"), 30),
        (("house -20", "alone +20", "house +20"), 60),
        (("house -20", "alone +20", "house +30"), 70),
        (("house -20", "alone +20", "house +10"), 50),
        (("house +20", "alone -20", "house +5"), 45),
        (("house +20", "alone -20", "house -20", "alone +20"), 40),  # and then that one was, too
        (("house +20", "alone -10", "house -20"), 30),  # half of the first one was
        # The house took its own step back, so nothing is left for a hand to take.
        (("house +20", "house -20"), 40),
        (("house +20", "house -20", "alone +20"), 40),
        (("house +20", "house -5", "alone +50"), 55),
        # A hand that goes further than the steps is that room's own.
        (("house +10", "alone +30", "house -10"), 40),
        (("house +10", "alone +30", "house +10", "alone -30"), 60),
        (("house +10", "alone +30", "house +10", "alone -35"), 55),
        (("house -10", "alone +30", "house -20"), 20),
        (("house +10", "alone +30", "house -10", "house +10", "alone -10"), 40),  # nothing left: a fresh start
        # A hand that turned a step back can turn it up again.
        (("house +10", "alone -5", "house +2", "alone +5"), 52),
    ],
)
def test_steps_in_both_directions_are_kept_or_taken_back_each_on_its_own(moves: tuple[str, ...], joins_at: int) -> None:
    house = _House()
    for who, step in (move.split() for move in moves):
        (house.house if who == "house" else house.alone)(int(step))

    assert house.joins(ROOM2) == joins_at


@pytest.mark.parametrize(
    ("stands", "moves", "joins_at"),
    [
        ({ROOM1: 95}, (("house", +10), ("alone", -10), ("house", -20)), 20),
        ({ROOM1: 5}, (("house", -10), ("alone", +10), ("house", +20)), 60),
        ({ROOM1: 95}, (("house", +10), ("house", -10)), 40),
        ({ROOM1: 95}, (("house", +10), ("house", -10), ("alone", +5)), 40),
        ({ROOM1: 10}, (("house", +20), ("alone", -20), ("house", -20)), 20),
        ({ROOM2: 95}, (("house", +20), ("alone", -20), ("house", -20)), 75),
        ({ROOM2: 10}, (("house", +20), ("alone", -20), ("house", -20)), 0),
    ],
)
def test_the_end_of_the_scale_changes_no_step_that_turns_round(
    stands: dict[str, int], moves: tuple[tuple[str, int], ...], joins_at: int
) -> None:
    house = _House(**stands)
    for who, step in moves:
        (house.house if who == "house" else house.alone)(step)

    assert house.joins(ROOM2) == joins_at


@pytest.mark.parametrize(("both", "joins_at"), [(False, 40), (True, 20)])
def test_a_step_one_box_kept_cancels_the_one_back_and_one_nobody_kept_does_not(both: bool, joins_at: int) -> None:
    house = _House()
    house.on.add(ROOM4)
    house.house(+20)
    house.alone(-20)
    if both:
        house.alone(-20, ROOM4)
    house.house(-20)

    assert house.joins(ROOM2) == joins_at


def test_a_box_that_heard_only_the_first_steps_hands_what_became_of_them_to_the_next() -> None:
    """Room 1 took its twenty back, room 4 came in and heard the twenty down, and room 1 is off by then."""
    house = _House()
    house.house(+20)
    house.alone(-20)
    assert house.joins(ROOM4) == 50
    house.goes_off(ROOM1)
    house.house(-20)

    assert house.joins(ROOM2) == 20


def test_after_a_restart_the_steps_before_it_count_in_full_against_the_ones_after() -> None:
    house = _House()
    house.house(+20)
    house.alone(-20)
    house.starts_again()
    house.house(-20)
    assert house.joins(ROOM2) == 40


def test_steps_a_box_took_as_it_joined_are_not_taken_again() -> None:
    """What it is owed adds up to nothing, so nothing in the saved state says it has taken them."""
    house = _House()
    house.house(+20)
    house.alone(-20)
    house.house(-20)
    assert house.joins(ROOM2) == 20
    house.goes_off(ROOM2)
    assert house.joins(ROOM2) == 20


@pytest.mark.parametrize(("stepped_since", "joins_at"), [(False, 20), (True, 45)])
def test_a_join_that_could_not_turn_the_box_down_leaves_the_steps_to_the_next(
    stepped_since: bool, joins_at: int
) -> None:
    """After another step nobody can say what those steps came to, and they count as what is owed."""
    house = _House()
    house.house(+20)
    house.alone(-20)
    house.house(-20)
    house.missed.joined(ROOM2, 20, owed=house.owed, levels=house.levels)
    if stepped_since:
        house.missed.stepped(+5, missed_by=[ROOM2], owed={}, before={ROOM1: 10}, after={ROOM1: 15})
        house.owed = {ROOM2: 5}
        house.levels[ROOM1] = 15
    house.missed.not_taken(ROOM2)

    assert house.joins(ROOM2) == joins_at


@pytest.mark.parametrize("fails", [(ROOM2,), (ROOM5,), (ROOM2, ROOM5)], ids=["the first", "the second", "both"])
def test_of_two_boxes_joining_at_once_each_one_that_failed_keeps_its_steps(fails: tuple[str, ...]) -> None:
    """The one box that heard the forty took them all back, so there is nothing for either to take."""
    house = _House(**{ROOM2: 14, ROOM5: 14})
    house.house(+40)
    house.alone(-40)
    owed = dict(house.owed)
    for box in (ROOM2, ROOM5):
        assert house.joins(box) == 14
    for box in fails:
        house.missed.not_taken(box)
        house.owed[box] = owed[box]
        house.goes_off(box)

    for box in fails:
        assert house.joins(box) == 14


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
