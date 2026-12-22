"""The house-volume rule: which volume report steps the whole house, and how far each box goes.

Decided by the user 2026-09-24 (OPEN-WORK rank 191). A person at one box taps a thumb once (up or
down; a hold was the trigger until 2026-09-25, when the hold became multiroom alone) and then uses
volume up or down; for as long as they keep doing that, the change applies to every box in the
house. The other boxes move by the SAME STEP, each from its own level, so a room that was
quieter than Room1 stays quieter. A box that is off hears nothing, so it is OWED the step and
takes it when it next joins.

**It is one key after the other because two at once cannot be sent.** Measured the same evening
(``docs/measurements/2026-09-24-thumb-and-volume.md``): with thumbs up held on the IR remote, the
volume key never reached the box, which reported nothing at all. And a volume key is never
forwarded to the master in any case - the box changes its own volume and REPORTS the result - so the
thumb opens a window and the box's reports inside it are the steps.

**Only the box that opened the window steps the house.** Every other box's report is either our own
write coming back or somebody else's hand, and reading either as a step would send it round again.

The clock is passed in on every call, as in ``longpress`` and ``dialling``: this module owns no
timer, does no I/O and logs nothing.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

__all__ = [
    "MAX_PAGE_STEP",
    "MAX_VOLUME",
    "OPEN_S",
    "OWN_REPORT_S",
    "PAGE_STEP",
    "RENEW_S",
    "HouseVolume",
    "MissedSteps",
    "mean_level",
    "owe",
    "stepped",
]

MAX_VOLUME = 100
"""The top of a SoundTouch's volume scale, as ``/volume`` reports and accepts it."""

PAGE_STEP = 2
"""How far one press of the web page's volume buttons moves the house, unless it is configured."""

MAX_PAGE_STEP = 10
"""The largest step the web page may ask for: a tenth of the scale, so no one press is a shock."""

OPEN_S = 4.0
"""How long after the thumb the first volume report may arrive.

Measured 2026-09-24: the hold fires at the threshold while the thumb is still down, the thumb came
up 0.5 to 1.8 s later, and the first report followed 0.22 to 0.55 s after that. Four seconds covers
that with room for a hand slower than the one measured, and is short enough that a volume change
somebody makes a minute later is their own room's again.
"""

RENEW_S = 3.0
"""How long each report keeps the window open for the next one.

A held volume key reports about every 300 ms, and a person tapping pauses to hear what they did;
three seconds covers the pause and closes soon after they stop."""


OWN_REPORT_S = 1.0
"""How long after our last write to a box its reports of the writes before that are awaited.

A report came up to 0.25 s from its touch (2026-09-21), so this is four times the longest one seen.
It is also the longest a level somebody sets by hand can be taken for one of ours.
"""

MAX_OWN_WRITES = 32
"""How many of our own writes to one box are remembered: far more than fit into a second of reports."""


@dataclass(slots=True)
class _OwnWrites:
    """The levels we sent one box and have not heard back yet, oldest first, and when the last one went."""

    levels: deque[int] = field(default_factory=lambda: deque[int](maxlen=MAX_OWN_WRITES))
    last_at: float = 0.0


def stepped(level: int, step: int) -> int:
    """A level moved by a step, stopped at zero and at the top of the scale."""
    return max(0, min(MAX_VOLUME, level + step))


def mean_level(levels: Collection[int]) -> int | None:
    """One level for several boxes, their rounded mean with a half rounded up; nothing for no box."""
    return (2 * sum(levels) + len(levels)) // (2 * len(levels)) if levels else None


def owe(owed: Mapping[str, int], device_ids: Iterable[str], step: int) -> dict[str, int]:
    """The steps each box that could not hear it is owed, with this one added.

    A box whose owed steps cancel out is dropped rather than kept at zero, so the state file only
    names boxes that still have something to take when they join.
    """
    after = dict(owed)
    for device_id in device_ids:
        after[device_id] = after.get(device_id, 0) + step
        if after[device_id] == 0:
            del after[device_id]
    return after


@dataclass(frozen=True, slots=True)
class _Heard:
    """What one box has kept of the steps another box missed, as of where it stood when last looked at."""

    kept: int
    own: int
    """How far a hand has turned it beyond those steps: that is its own room, and no step."""
    stands: int

    def turned_to(self, stands: int, *, owed: int) -> _Heard:
        """The same box standing at ``stands`` now: whatever is between the two, a hand did.

        A hand first gives back what it had turned the box beyond the steps. After that it takes
        steps back, as far as nothing kept, or turns up again what was taken back, as far as
        ``owed``, which is what is left of the steps when nobody turns anything.
        """
        by_hand = stands - self.stands
        reaches = by_hand
        if self.own * by_hand < 0:
            reaches = by_hand + self.own if abs(by_hand) > abs(self.own) else 0
        kept = max(min(0, self.kept, owed), min(max(0, self.kept, owed), self.kept + reaches))
        return _Heard(kept=kept, own=self.own + by_hand - (kept - self.kept), stands=stands)


class MissedSteps:
    """Which boxes heard the steps another box is owed, and how much of those steps they have kept.

    The house turned up by 73 at the one box playing, and that box turned down again on its own by
    71, leaves a box that was off owing 73 that nobody hears any more: it takes two. So what a box
    kept is followed from step to step. A hand takes back only steps made before it, and one taken
    back does not cancel a later one the other way: up 20, back 20 alone, down 20 is a house that
    went down by 20, although what is owed adds up to nothing. A step cut off at the end of the
    scale is kept whole, because nobody took it back.

    Not in the saved state: after a restart nobody can say what became of the steps before it. A box
    takes those in full, and the ones after it are compared as always.
    """

    def __init__(self) -> None:
        self._heard: dict[str, dict[str, _Heard]] = {}
        """Per box that missed steps, and per box that heard any of them."""
        self._taken: dict[str, dict[str, _Heard]] = {}
        """What each box took as it joined, for as long as the join may still turn out not to have moved it.

        Per box, because a pass takes all the boxes that came on in at once.
        """

    def kept(
        self,
        device_id: str,
        *,
        owed: Mapping[str, int],
        levels: Mapping[str, int],
        asked_for: frozenset[str] = frozenset(),
    ) -> int:
        """How much of what this box missed it takes, were it to join now.

        That of the box that comes nearest to all of it, so one box turned back on its own takes
        nothing from the others. A box whose level is not known says nothing, and with none left to
        say anything the whole of it is taken. ``asked_for`` holds the boxes this is being worked
        out for, so two boxes never ask each other.
        """
        whole = owed.get(device_id, 0)
        heard = self._as_of_now(device_id, owed=owed, levels=levels, asked_for=asked_for)
        said = [heard[box].kept for box in heard if box in levels and box not in asked_for]
        return min(said, key=lambda kept: (abs(kept - whole), kept), default=whole)

    def _as_of_now(
        self,
        device_id: str,
        *,
        owed: Mapping[str, int],
        levels: Mapping[str, int],
        asked_for: frozenset[str] = frozenset(),
    ) -> dict[str, _Heard]:
        """Every box that heard steps this one missed, with what hands did since taken in where its level is known."""
        asking = asked_for | {device_id}
        whole = owed.get(device_id, 0)
        return {
            box: heard.turned_to(self._stands(box, owed=owed, levels=levels, asked_for=asking), owed=whole)
            if box in levels and box not in asking
            else heard
            for box, heard in self._heard.get(device_id, {}).items()
        }

    def _stands(
        self, box: str, *, owed: Mapping[str, int], levels: Mapping[str, int], asked_for: frozenset[str]
    ) -> int:
        """Where a box stands, one that is off itself where it would once it had joined.

        Else its level would say that the steps it is owed were taken back.
        """
        return levels[box] + self.kept(box, owed=owed, levels=levels, asked_for=asked_for)

    def can_compare(self, device_id: str, *, levels: Mapping[str, int]) -> bool:
        """Whether any box that heard this one's missed steps says what became of them. If not, they count in full."""
        return any(box in levels for box in self._heard.get(device_id, {}))

    def stepped(
        self,
        step: int,
        *,
        missed_by: Collection[str],
        owed: Mapping[str, int],
        before: Mapping[str, int],
        after: Mapping[str, int],
    ) -> None:
        """The house made a step. Asked BEFORE it is added to ``owed``.

        ``before`` is every known level, ``after`` that of each box that heard the step. One that
        hears its first step for a box already owed some counts as having kept what was kept so far:
        it took them at its own join, or the service was started again since.
        """
        moved = {box: level - before[box] for box, level in after.items() if box in before}
        moved |= dict.fromkeys(missed_by, step)
        heard: dict[str, dict[str, _Heard]] = {}
        for device_id in {*self._heard, *owed, *missed_by}:
            mine = step if device_id in missed_by else 0
            kept = self.kept(device_id, owed=owed, levels=before) + mine
            boxes = {
                box: _Heard(kept=was.kept + mine, own=was.own, stands=was.stands + moved[box]) if box in moved else was
                for box, was in self._as_of_now(device_id, owed=owed, levels=before).items()
            }
            for box in after:
                if box != device_id and box in before and box not in boxes:
                    stood = self._stands(box, owed=owed, levels=before, asked_for=frozenset({device_id}))
                    boxes[box] = _Heard(kept=kept, own=0, stands=stood + moved[box])
            if owed.get(device_id, 0) + mine or any(was.kept for was in boxes.values()):
                heard[device_id] = boxes
        self._heard = heard
        self._taken.clear()

    def joined(self, device_id: str, level: int, *, owed: Mapping[str, int], levels: Mapping[str, int]) -> None:
        """A box is put at ``level`` as it joins, with what it missed. Asked BEFORE that leaves ``owed``.

        From here on it is one of the boxes that heard what every other box still misses.
        """
        heard: dict[str, dict[str, _Heard]] = {}
        for other in {*self._heard, *owed} - {device_id}:
            boxes = self._as_of_now(other, owed=owed, levels=levels)
            was = boxes.get(device_id) or _Heard(kept=self.kept(other, owed=owed, levels=levels), own=0, stands=level)
            heard[other] = boxes | {device_id: _Heard(kept=was.kept, own=was.own, stands=level)}
        self._taken[device_id] = self._heard.get(device_id, {})
        self._heard = heard

    def not_taken(self, device_id: str) -> None:
        """The box could not be moved as it joined, so it still misses the steps :meth:`joined` gave it.

        Unless the house has stepped since: then nobody can say any more what those steps came to.
        """
        if taken := self._taken.pop(device_id, None):
            self._heard[device_id] = taken


class HouseVolume:
    """The last level each box is known to be at, and which box's window is open until when."""

    def __init__(self) -> None:
        self._levels: dict[str, int] = {}
        self._open_until: dict[str, float] = {}
        self._heard: dict[str, int] = {}
        """The last level each box REPORTED, which is behind ``_levels`` while a write of ours is out."""
        self._own_writes: dict[str, _OwnWrites] = {}
        self._reported_before_the_answer: set[str] = set()
        """Boxes that named our last write before they answered it: what they said since is newer."""
        self._unheard: set[str] = set()
        """Boxes whose notification channel is down: what becomes of their level, nobody tells us."""
        self._unheard_since_write: set[str] = set()
        """Boxes that could not be heard at some moment since our last write to them was sent."""
        self._last_known: dict[str, int] = {}
        """The newest level known of a box whose level is not known now (:meth:`last_known`)."""

    def channel_lost(self, device_id: str) -> None:
        """Nobody hears this box now, and a hand may turn it: its level is not known any more.

        It stays unknown until the box reports one or is written with its channel up. Our own writes
        stay remembered: a report of one can still come once the channel is back.
        """
        self._unheard.add(device_id)
        self._forget_the_level(device_id)

    def channel_open(self, device_id: str) -> None:
        """This box is heard again, from here on: what it did until now it does not say again."""
        self._unheard.discard(device_id)
        self._forget_the_level(device_id)

    def can_be_heard(self, device_id: str) -> bool:
        """Whether this box's notification channel is up, so a change of its level would be reported."""
        return device_id not in self._unheard

    def heard_since_our_write(self, device_id: str) -> bool:
        """Whether a hand that turned this box after our last write would have been heard."""
        return device_id not in self._unheard_since_write

    def _forget_the_level(self, device_id: str) -> None:
        self._unheard_since_write.add(device_id)
        if device_id in self._levels:
            self._last_known[device_id] = self._levels.pop(device_id)
        self._heard.pop(device_id, None)

    def open(self, device_id: str, *, at: float) -> None:
        """A thumb was tapped once at this box: its next reports step the house."""
        self._open_until[device_id] = at + OPEN_S

    def close(self, device_id: str) -> None:
        """The volume keys are the room's again: the tap became a double tap, or the page moved the house.

        A single tap opens the window AT ONCE rather than after waiting to see whether a second tap
        follows, because the first volume report lands 0.22 to 0.55 s after the thumb comes up
        (measured 2026-09-24) - inside any dialling window. So the second tap has to take it back.
        """
        self._open_until.pop(device_id, None)

    def level_of(self, device_id: str) -> int | None:
        """The level a box last reported or was set to, or nothing while neither was heard."""
        return self._levels.get(device_id)

    def last_known(self, device_id: str) -> int | None:
        """The level of a box, or the newest one there was while it is not known: heard, or taken from us.

        Only for judging what a box kept of the house's steps. A hand may have turned it since, so no
        step starts from this and nothing shows it.
        """
        return self._levels.get(device_id, self._last_known.get(device_id))

    def writing(self, device_id: str, level: int, *, at: float) -> None:
        """We are about to set this box. Said BEFORE the write, whose report can overtake its answer.

        The report of each write names the level of that write, and it comes later than the next
        step may. Read as the box's level, it would take the box back to where it was, and the next
        step would start from there: five quick steps were heard as three.
        """
        own = self._own_writes.get(device_id)
        if own is None or at > own.last_at + OWN_REPORT_S:
            own = self._own_writes[device_id] = _OwnWrites()
        own.levels.append(level)
        own.last_at = at
        self._reported_before_the_answer.discard(device_id)
        if device_id not in self._unheard:
            self._unheard_since_write.discard(device_id)

    def answered(self, device_id: str, level: int) -> bool:
        """A box said its level because the house asked: written down only if nothing newer is known.

        The answer is what the box said when the question arrived, so a report it sent while the
        answer was on the way is newer, and a write of ours that is still out will move it. Either
        keeps the answer out, and so does a channel that went down meanwhile: a level counts only
        while a hand that turns the box would be heard. Whether it was written down is the answer.
        """
        if device_id in self._levels or device_id in self._own_writes or not self.can_be_heard(device_id):
            return False
        self._levels[device_id] = level
        return True

    def wrote(self, device_id: str, level: int) -> None:
        """We set this box, and it took it: its own report of that level is then no change.

        Known only when the box could be heard all the while: else a hand may have turned it since.
        Nor when its report came before its answer, for a hand reported after that is newer.
        """
        self._last_known[device_id] = level
        if self.heard_since_our_write(device_id) and device_id not in self._reported_before_the_answer:
            self._levels[device_id] = level

    def reported(self, device_id: str, level: int, *, at: float) -> int | None:
        """Write down a box's level, and answer the house step when it is one.

        A step is a CHANGE reported by the box whose window is open, measured from its previous
        report. A box never heard before has nothing to measure from, so its first report is only
        written down, and the next one counts. The report of a level we wrote is never a step, and
        one of a write we have followed with another does not move the level either. Nor does a hand
        our write has gone over: the box took our level after it, and is at that.
        """
        moved = self.turned_by(device_id, level, at=at)
        overtaken = self._is_an_overtaken_write(device_id, level, at=at)
        self._heard[device_id] = level
        if overtaken:
            return None
        own = self._own_writes.get(device_id)
        if own is None or self._levels.get(device_id) != own.levels[-1]:
            self._levels[device_id] = level
        until = self._open_until.get(device_id)
        if until is None or at > until:
            self._open_until.pop(device_id, None)
            return None
        self._open_until[device_id] = max(until, at + RENEW_S)
        return moved or None

    def turned_by(self, device_id: str, level: int, *, at: float) -> int | None:
        """How far a hand moved the box to report this. Asked BEFORE ``reported``.

        Zero for a level of ours coming back, and nothing when no level is known to measure from.

        While a write of ours is unreported, the box may have been turned before it took the write or
        after it, and the report does not say which. A hand moves a box a little at a time, so it is
        measured from the nearer of the two: what the box last said, and what we wrote. Measured
        from the level written alone, a 4 reported behind our 32 would be a turn of -28.
        """
        known = self._levels.get(device_id)
        if self.write_is_out(device_id, at=at):
            written = self._own_writes[device_id].levels
            if level in written:
                return 0
            heard = self._heard.get(device_id)
            if heard is not None:
                return min(level - heard, level - written[-1], key=abs)
        return None if known is None else level - known

    def write_is_out(self, device_id: str, *, at: float) -> bool:
        """Whether a write of ours to this box is still unreported, and not yet given up on."""
        own = self._own_writes.get(device_id)
        return own is not None and at <= own.last_at + OWN_REPORT_S

    def turned_by_hand(self, device_id: str, level: int, *, at: float) -> bool:
        """Whether a person made this report, at a box the pause took to zero. Asked BEFORE ``reported``.

        A box reports in the order things happened to it, so while a write of ours is still
        unreported this report is of something before that write: an earlier write of ours, a level
        on the way down, or a hand from before the pause. Once the box has said the last level we
        gave it, only a hand changes it. A write whose report never comes is waited for no longer
        than ``OWN_REPORT_S``.

        Zero is never a hand here: it is what our own mute says, however late, and a box at zero
        cannot be turned lower. Nor is a level the box is known to be at already, which a mute key
        reports again.
        """
        if self.write_is_out(device_id, at=at):
            return False
        return level > 0 and level != self._levels.get(device_id)

    def _is_an_overtaken_write(self, device_id: str, level: int, *, at: float) -> bool:
        """Whether this report is of a level we wrote and have written over since.

        Reports come in the order of the writes, so one of them settles every write before it. It
        stays in the list itself, because the same level may be reported twice. The report of the
        newest write ends the list: from then on every report is somebody's hand. Its level is
        written down here, so a hand that moved the box between two writes of ours does not make a
        step of the second one.
        """
        own = self._own_writes.get(device_id)
        if own is None:
            return False
        if at > own.last_at + OWN_REPORT_S:
            del self._own_writes[device_id]
            return False
        if level not in own.levels:
            return False
        for _ in range(own.levels.index(level)):
            own.levels.popleft()
        if len(own.levels) > 1:
            return True
        del self._own_writes[device_id]
        self._reported_before_the_answer.add(device_id)
        self._levels[device_id] = level
        return False
