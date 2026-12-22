"""Who belongs in the zone, decided from what the speakers said and from nothing else.

A software master collapses the four-way classification the hardware one needed: a member sends
its press to us explicitly, so the only question left is who WANTS to be in. The design's four
cases are STANDBY (out, and POWER on brings it back), AUX or Bluetooth (out until the person comes
back by themselves), unreachable (left alone until a timeout), and everything else.

That last case is where the design answers itself twice: it says "anything else is a member", and
it justifies the AUX rule with "somebody listening on the aux input is not overridden". For a
source nobody has measured those two point opposite ways. Settled with the user 2026-09-07: a
speaker is a member only when it is known to be playing OURS. A wrong answer then costs a box that
could have played and did not, instead of music taken away from somebody in the room.

That choice is also why no Bluetooth spelling appears in this file. Under a blocklist its exact
string would have to be right or the rule would silently not fire, and it has never been measured
here; under this one it needs no entry at all.

**Playing our stream is not a source string.** Measured 2026-09-06: a box playing the master's
stream and a box playing its own internet radio both report ``LOCAL_INTERNET_RADIO``, and what
separates them is the device id inside the ``<nowPlaying>`` element - its own when it is alone,
the master's when it is ours.

**A wake has a lifetime, and only internet radio carries it.** A press at a sleeping box proves
somebody is there seconds before the box says anything itself - measured 2026-09-08, waits of
4.45 s, 3.5 s and 0.17 s between the press and the box's first report - so the press marks a wake
(:meth:`Membership.woke`) and the wake counts for :data:`WAKE_WINDOW_S`. What a box reports between
leaving standby and settling on a source is still uncaptured, so the window is bounded by the
sources themselves: it begins on standby-to-internet-radio, survives further internet radio (the
box's OWN station, which is what it names first), and is ended at once by any other source. A box
woken directly onto AUX is therefore never taken, where it used to be a member for one frame.

**INVALID_SOURCE names no source, so it takes no box out of our stream, and it ends no wake and no
hand-over of a station either.** Measured in the house's
log of 2026-12-21 and 22: three times a box in the zone reported it while it played our stream, and
each time its transport went on reporting PLAYING, in one case for 13 minutes, until the house
stopped the stream. Read as "gone elsewhere" it let that box go, and with the last box went the
station. A box that did go elsewhere names where: another source, a stream of its own, or standby.
Between its join and its first word of our stream a box is held by its wake alone, so a wake it
ended would let the box go the same way. Once they have run out it counts, if the box has said nothing
since. Of any other box it is taken as the source it is on at once.

Nothing here acts. It answers which speakers should be in the zone; ``ZoneMaster.add_slave`` and
``slave_left`` remain the only things that change one.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .enums import SourceName

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Sequence

    from .events import SpeakerEvent
    from .speakers import Speaker

__all__ = ["UNREACHABLE_TIMEOUT_S", "WAKE_WINDOW_S", "Membership"]

UNREACHABLE_TIMEOUT_S = 900.0
"""How long a speaker may say nothing before it stops counting as a member.

Fifteen minutes because one box is on radio and drops out for minutes at a time (OPEN-WORK rank
50). A dead spot must not empty the zone, and the cost of waiting is a speaker that is listed as a
member while it is off the air, which changes nothing anybody can hear.
"""


WAKE_WINDOW_S = 20.0
"""How long a wake counts as a reason to be in the zone.

A wake is a guess with evidence behind it - somebody pressed a key - and this is what bounds the
guess. It has to outlast the longest take-in, because ``_take_in`` waits up to
:data:`soundtouch_zonemaster.adapters.soundtouch.zone_master.FIRST_BYTES_TIMEOUT_S` (10 s) for the
station's first bytes and then asks who belongs AGAIN before it sends anything: a shorter window
would drop the very box the stream
was being fetched for. Twenty seconds costs nothing after that, because a box that joined reports
our stream and is held by :meth:`Membership._plays_our_stream` instead.
"""


@dataclass
class _Heard:
    """The last thing one speaker said about itself."""

    last_seen: float
    source: str | None = None
    stream_owner: str | None = None
    woke_at: float | None = None
    """When this box was last seen waking, or ``None`` while it is not.

    Set by the standby-to-something transition and by :meth:`Membership.woke`, which is a press a
    person made at a sleeping box. Cleared by any source that is not internet radio - so the box's
    OWN station, which is what a woken box names first, does not end its own wake. INVALID_SOURCE
    names none.
    """
    remembered: bool = False
    """Set only by :meth:`Membership.restore`, and cleared by the first source the box names."""
    pressed_off_at: float | None = None
    """When the house last pressed this box's POWER key to switch it off, or ``None``.

    Set by :meth:`Membership.pressed_off` and cleared by the next source the box names, whatever it
    is: that report says what the press did.
    """
    handed_at: float | None = None
    """When the house last handed this box a station with a ``/select`` of its own, or ``None``.

    That ``/select`` wakes the box, and a station that is not one of its presets may bring no report
    of its own. It answers :meth:`is_waking` only - the page's reading - and never who belongs: a box
    handed the channel ALONE is out of multiroom, and counting it as a wake would take it in. Cleared
    by the next source the box names, and by the house switching it off.
    """
    no_source: bool = False
    """It said INVALID_SOURCE while it was coming on, and has named no source since (:meth:`Membership._of`)."""
    let_go: bool = False
    """The house dissolved its zone under this box, which has not said since what became of it."""


class Membership:
    """The decision, and the little state it is made from. No I/O, so a test needs no speaker."""

    def __init__(
        self,
        *,
        master_device_id: str,
        now: Callable[[], float],
        unreachable_timeout_s: float = UNREACHABLE_TIMEOUT_S,
        wake_window_s: float = WAKE_WINDOW_S,
        consoles_allowed: Collection[str] = (),
    ) -> None:
        self.master_device_id = master_device_id
        self.now = now
        self.unreachable_timeout_s = unreachable_timeout_s
        self.wake_window_s = wake_window_s
        self.consoles_allowed = frozenset(consoles_allowed)
        self._heard: dict[str, _Heard] = {}

    def observe(self, event: SpeakerEvent) -> None:
        """Take in one event. Anything that names a speaker proves it is alive."""
        if not event.device_id:
            return
        heard = self._of(event.device_id)
        if heard is None:
            heard = _Heard(last_seen=event.received_at)
            self._heard[event.device_id] = heard
        heard.last_seen = event.received_at
        if event.source is None:
            return
        if event.source == SourceName.INVALID_SOURCE:
            if self._plays_our_stream(heard):
                return
            if self._is_coming_on(heard):
                heard.no_source = True
                return
        heard.no_source = False
        heard.pressed_off_at = None
        heard.handed_at = None
        if event.source == SourceName.LOCAL_INTERNET_RADIO:
            # Internet radio is the one source that may BEGIN a wake and the one that may not end
            # one. It begins it because that is what a box switched on names first, its own last
            # station; it may not end it because under the old single-frame flag exactly that
            # report cleared the wake, and a box that spoke twice before a pass reached it fell
            # out again and could only be taken in by being switched off and on.
            if heard.source == SourceName.STANDBY:
                heard.woke_at = event.received_at
        else:
            # Everything else ends the wake at once, the window notwithstanding. AUX is why: with
            # a lifetime instead of a single frame, a box woken straight onto its aux input would
            # otherwise be held as a member for the whole window and taken over, and the rule the
            # user settled is that music is never taken away from somebody in the room. It costs
            # the one chance a wake onto an unmeasured source used to have, in the safe direction.
            heard.woke_at = None
        heard.source = event.source
        heard.stream_owner = event.stream_owner
        heard.remembered = False
        if not self._plays_our_stream(heard):
            # Our own stream is the one answer that settles nothing: the zone is gone, so a frame
            # still naming it was written before the box was let go.
            heard.let_go = False

    def _of(self, device_id: str) -> _Heard | None:
        """What this box said last, one that said it has no source while it was coming on taken at its word by now.

        Every reading goes through here, because nothing happens at the moment a wake or a hand-over
        runs out: a box handed a station it cannot play says so once, and may then stay silent.
        """
        heard = self._heard.get(device_id)
        if heard is not None and heard.no_source and not self._is_coming_on(heard):
            heard.no_source = False
            heard.source = SourceName.INVALID_SOURCE
            heard.stream_owner = None
            heard.remembered = False
            heard.let_go = False
        return heard

    def woke(self, device_id: str, *, at: float) -> None:
        """A person pressed something at a box that still reads STANDBY.

        A preset, usually - but a box switched on resumes whatever it had last, and that need not
        be one of its six presets. It reports such a selection as preset 0, and the press is a
        person standing there either way.

        The press is what proves somebody is there, and it arrives seconds before the box says so
        itself: measured in the eighth live run 2026-09-08, a box pressed at 03:00:42.99 named no
        source until 03:00:46.472, and the service spent those 3.5 s knowing about the press and
        waiting anyway. Three observations of that wait - 4.45 s, 3.5 s and 0.17 s - so it is not
        a constant to design around either.

        It marks the wake and NOTHING else. In particular it does not touch ``source``, because
        :meth:`is_asleep` is what decides whether a press may choose the channel for the whole
        house, and a press that made the box read as awake would let a wake in one room move every
        other room to whatever that one last played.

        A box nobody has heard of is not introduced by a press. Liveness is not membership here
        either, and the service only asks this about a box it already knows is asleep.
        """
        heard = self._of(device_id)
        if heard is not None:
            heard.woke_at = at

    def pressed_off(self, device_id: str, *, at: float) -> None:
        """The house pressed POWER at this box to switch it off, and the box has not said so yet.

        POWER toggles, so until the box reports, the press is the only evidence it is going to
        standby: :meth:`is_going_off` answers it for :data:`WAKE_WINDOW_S`, which is far longer
        than a box takes to report its standby and short enough that a lost press does not leave
        the box read as off while it plays. A wake it was still in is over: it was switched off.
        """
        heard = self._of(device_id)
        if heard is not None:
            heard.pressed_off_at = at
            heard.woke_at = None
            heard.handed_at = None

    def handed_a_station(self, device_id: str, *, at: float) -> None:
        """The house's ``/select`` woke this box onto a station, and the box has not said so yet.

        The page decides on what this box reads, and a box woken onto a selection that is not one
        of its presets may name no source of its own at all (measured 2026-09-20: a box woken onto
        such a selection named none for hours). So :meth:`is_waking` answers it for :data:`WAKE_WINDOW_S`, the
        window a press is given. It is NOT a wake: membership never reads it, so a box handed the
        channel on its own stays out of the zone.
        """
        heard = self._of(device_id)
        if heard is not None:
            heard.handed_at = at

    def is_waking(self, device_id: str) -> bool:
        """Whether this box still reads STANDBY while a wake or a hand-over noted for it is live: it is coming on."""
        heard = self._of(device_id)
        if heard is None or heard.source != SourceName.STANDBY:
            return False
        return self._is_coming_on(heard)

    def is_going_off(self, device_id: str) -> bool:
        """Whether this box names a source other than STANDBY while the house's press to switch it off is recent."""
        heard = self._of(device_id)
        if heard is None or heard.pressed_off_at is None or heard.source == SourceName.STANDBY:
            return False
        return self.now() - heard.pressed_off_at <= self.wake_window_s

    def seen(self, device_id: str, *, at: float) -> None:
        """Note that a speaker is there, and nothing about what it is playing.

        A member playing our stream has nothing to say on its notification channel and says
        nothing, so without this it would age out of the zone while it is playing exactly what we
        sent it - the music stopping with nobody having touched anything. What proves it is there
        is the state report it sends on the transport channel about once a second.

        A box nobody has heard of stays unknown: liveness is not membership, and a report says
        only that something is at the other end.
        """
        heard = self._of(device_id)
        if heard is not None:
            heard.last_seen = at

    def is_asleep(self, device_id: str) -> bool:
        """Whether the last source this box named was STANDBY.

        Asked while a box is WAKING, which is the only moment it answers something the caller
        cannot see for itself: a selection frame names no source, so this still says STANDBY over
        the 101 to 199 ms between the frame in which a woken box names its preset and the
        ``nowPlayingUpdated`` in which it says it has left standby (four wakes, 2026-09-07).

        A box nobody has heard a source from is NOT asleep. The service asks every box what it is
        playing when the registry first lists it - at start and later alike, right after the read
        that listed it - so the unknown case is the gap between a box being listed
        and its answer arriving, or a box that never answered. Treating that as awake costs at most
        one channel change the person asked for.
        """
        heard = self._of(device_id)
        return heard is not None and heard.source == SourceName.STANDBY

    def last_source(self, device_id: str) -> str | None:
        """The last source this box named, None while it has named none (the page shows it as unknown)."""
        heard = self._of(device_id)
        return None if heard is None else heard.source

    def switched_off(self, device_id: str) -> None:
        """The house released this box from its zone to switch it off: it is in standby from here.

        A released box reports STANDBY about 48 ms after it answers (measured 2026-09-24), and until
        that report lands it still reads as playing our stream - so the next pass would take it
        straight back in. Recording the standby now is what the report would say a moment later;
        any source the box names after it replaces it, as always.
        """
        heard = self._of(device_id)
        if heard is not None:
            heard.source = SourceName.STANDBY
            heard.stream_owner = None
            heard.no_source = False
            heard.woke_at = None
            heard.handed_at = None
            heard.remembered = False

    def restore(self, device_ids: Iterable[str], *, at: float) -> None:
        """Take a previous run's members as members again, until the boxes themselves say otherwise.

        A restart must not empty the zone, and the boxes are under no obligation to say anything
        after one: a box playing our stream sends nothing until something changes, and a box off
        the air says nothing at all. So what was recorded counts - and the first thing a box says,
        a frame or its answer to the start-up question, replaces it.
        """
        for device_id in device_ids:
            self._heard.setdefault(device_id, _Heard(last_seen=at, remembered=True))

    def zone_dissolved(self, device_ids: Iterable[str]) -> None:
        """Note the boxes a dissolved zone held: each falls asleep, and says so only a moment later.

        It does not change who belongs. It answers :meth:`is_let_go`, and stands until the box
        names a source other than our stream or the zone takes it in again (:meth:`taken_in`).
        """
        for device_id in device_ids:
            heard = self._of(device_id)
            if heard is not None:
                heard.let_go = True

    def taken_in(self, device_id: str) -> None:
        """A zone holds this box again, so what an earlier one did to it is over."""
        heard = self._of(device_id)
        if heard is not None:
            heard.let_go = False

    def is_let_go(self, device_id: str) -> bool:
        """Whether the last word of this box is from before its zone was dissolved.

        Such a box still reads as playing our stream, or as waking, while it is falling asleep. So
        it may belong, and it is no evidence that anybody hears the house.
        """
        heard = self._of(device_id)
        return heard is not None and heard.let_go

    def target_members(self, speakers: Sequence[Speaker]) -> frozenset[str]:
        """Which of the speakers the registry lists should be in the zone right now."""
        return frozenset(s.device_id for s in speakers if self._belongs(s))

    def _belongs(self, speaker: Speaker) -> bool:
        if speaker.is_console and speaker.device_id not in self.consoles_allowed:
            return False
        heard = self._of(speaker.device_id)
        if heard is None:
            return False
        if self.now() - heard.last_seen > self.unreachable_timeout_s:
            return False
        waking = self._still_waking(heard)
        if heard.source == SourceName.STANDBY and not waking:
            # A live wake outranks the source, and only here: the box was pressed and has not yet
            # said what it is doing, which is the whole of rank 16. A box that REPORTS standby
            # after its wake has gone back to sleep, and ``observe`` has cleared the wake for it.
            return False
        return self._plays_our_stream(heard) or waking or heard.remembered

    def _still_waking(self, heard: _Heard) -> bool:
        """Whether this box's wake is recent enough to still count as a reason to be in."""
        return heard.woke_at is not None and self.now() - heard.woke_at <= self.wake_window_s

    def _is_being_handed_a_station(self, heard: _Heard) -> bool:
        """Whether the house handed this box a station so recently that it may not have said so yet."""
        return heard.handed_at is not None and self.now() - heard.handed_at <= self.wake_window_s

    def _is_coming_on(self, heard: _Heard) -> bool:
        """Whether a wake or a hand-over noted for this box is live."""
        return self._still_waking(heard) or self._is_being_handed_a_station(heard)

    def _plays_our_stream(self, heard: _Heard) -> bool:
        """Our stream, not merely internet radio. The owner is the whole difference."""
        return heard.source == SourceName.LOCAL_INTERNET_RADIO and heard.stream_owner == self.master_device_id
