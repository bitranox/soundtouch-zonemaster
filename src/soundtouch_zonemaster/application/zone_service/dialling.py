"""Numbers, steps and the calibration: what a completed press sequence does to the house.

Ninth in the chain. It sits above the zone because a completed number changes what the whole
zone is playing, above the preferences because a calibration writes what it measured as two of
them, and below the key reading because reading a key must never wait for a speaker: what is
fast (writing down what was pressed) happens there, and what is slow (talking to boxes) happens
here, on a worker of its own.

That worker sleeps to the earliest pending deadline and re-reads it after every wake, because a
digit arriving during the sleep MOVES it - which is what makes four digits 0.9 s apart one number
instead of four.
"""

import asyncio
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ...domain.browse import PlayAnswer, PlayOutcome
from ...domain.channellist import reserved_for_the_library
from ...domain.enums import ChannelKind, KeyName
from ...domain.library import PickReason, fallback_direction
from ...domain.logfn import ERROR_KIND
from ...domain.preferences import PreferenceName, PreferenceSource
from ..errors import StoreError
from .constants import DIAL_TICK_S, MIN_CHANNELS_TO_STEP
from .pause import HousePause

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from ...domain.channellist import Channel
    from ...domain.dialling import DigitIgnored
    from ...domain.library import LibraryPick
    from ...domain.longpress import Hold
    from ...domain.presses import Press
    from ..ports import ZoneMasterPort

__all__ = ["Dial", "Dialling"]


STEP_OF: dict[str, int] = {KeyName.NEXT_TRACK: 1, KeyName.PREV_TRACK: -1}
"""Which key is a step and in which direction. A key absent from this is not a step."""

ROTATION_OF: dict[str, bool] = {KeyName.THUMBS_UP: True, KeyName.THUMBS_DOWN: False}
"""Which thumb puts the playing channel into the rotation and which takes it out.

The user's decision of 2026-09-07 over two other shapes for the thumbs. The design had them set
and clear a favourite mark that nothing anywhere ever read; this reads it on every step. Since
2026-09-25 it takes a HOLD, because one stray touch changed the rotation for the whole house and
nothing audible said so. The same map says which way a double tap moves a box: up is in, down out.
"""


@dataclass(frozen=True, slots=True, kw_only=True)
class Dial:
    """One completed number on its way to the zone: who asked, and its place in the order of wishes.

    ``device_id`` is the box it was pressed at, and None for the house's web page, which is no box:
    it is never out of multiroom and nothing is taken in for it. ``ticket`` is the count the number
    completed at and ``audience`` who it plays for (``ServiceState._audience_of``); the two decide
    which of two numbers still being asked is the later wish. ``switch_on`` says that the house was
    off when the page asked, so booking the number turns it on; a key never does. ``asked_by`` is the
    browser's address for the page's number, which the log names; None for a key. ``direction`` is
    the way a library station that gives no audio is passed over along its shelf
    (``fallback_direction``): -1 when a previous led to it, +1 otherwise.
    """

    device_id: str | None
    number: str
    ticket: int
    audience: str | None
    switch_on: bool = False
    asked_by: str | None = None
    direction: int = 1


class Dialling(HousePause):
    """What a press, a dialled number, a step and a calibration do once the pressing stops.

    What a press MEANS lives here rather than with the frames that carry it, because this is
    the class that drains the pairing - on the worker that can act at a moment no frame arrived
    at, which is where a selection nobody confirmed is finally dropped. The reader above writes
    each frame down and asks for the same drain, so that an ordinary press is still decided the
    instant its confirmation lands rather than at the next tick.
    """

    async def _complete_dialled_numbers(self) -> None:
        """Sleep to the earliest pending number's deadline, then read whatever is complete.

        It sleeps rather than polls, and it re-reads the deadline after every wake, because a digit
        arriving during that sleep MOVES it: that is what makes four digits 0.9 s apart one number
        instead of four. Reading events stays where it is - the lesson from M1 is that the task
        which waits must not be the task which reads.
        """
        while True:
            await self._tell_the_house_a_calibration_began()
            deadline = self._earliest_deadline()
            if deadline is None:
                # Nobody is mid-gesture, which is the one moment the dialler and the hold rule may
                # be handed a changed window or hold.
                self._settle_the_dial_numbers()
                # Nothing is being dialled: sleep until a digit lands, which costs nothing.
                await self._dialled.wait()
                self._dialled.clear()
                continue
            waiting = deadline - time.time()
            if waiting > 0:
                # A short slice rather than one sleep to the deadline, because a digit arriving
                # during it MOVES that deadline and the loop has to see the new one. The slice
                # only runs while somebody is mid-number, so it is a fraction of a second after a
                # keypress and never while the house is idle.
                #
                # Deliberately NOT asyncio.wait_for: it turns a cancellation that races its own
                # deadline into TimeoutError, so a handler catching TimeoutError swallows the
                # cancel and the task outlives its loop. Measured here on 2026-09-07 - the suite
                # hung in pytest-asyncio's loop finalizer, waiting for exactly that task.
                await asyncio.sleep(min(waiting, DIAL_TICK_S))
                continue
            now = time.time()
            # Before everything else it feeds. A selection whose confirmation never came is dropped
            # here, and a press whose confirmation came late becomes a digit here - so draining it
            # after the dialler would let the number complete without that digit, which is the
            # whole defect this was built for.
            self._read_what_the_presses_now_say(at=now)
            await self._read_the_calibration(at=now)
            # Before the steps, because a hold drops what the same gesture collected on its way
            # down: drained the other way round, the tap would act and the hold act again.
            for device_id, hold in self._longpresses.due(at=now):
                await self._a_held_key(device_id, hold)
            for device_id, number in self._dialler.due(at=now, still_pressing=self._presses.pending):
                await self._dialled_number(device_id, number)
            for device_id, steps in self._dialler.steps_due(at=now, still_stepping=self._stepping):
                await self._stepped(device_id, steps)

    def _read_what_the_presses_now_say(self, *, at: float) -> None:
        """Act on every press the rule can now report, in the order the keys went down."""
        for device_id, press in self._presses.due(at=at):
            self._a_press(device_id, press)

    def _ignored_while_off(self, device_id: str, what: str) -> bool:
        """Whether the house is switched off, in which case what a person did is said and dropped.

        Off is hands-off (user, 2026-10-01, OPEN-WORK 237 option B): the house comes back on exactly
        as it was switched off. A box still plays its own preset meanwhile - that is the speaker,
        not us - but nothing pressed then is booked for later. Booked, a number dialled while the
        house was off became the channel every room started on at the next switch-on, and a box
        that had been taken out of multiroom was let back in by being switched on, so an update, a
        test or a press made an hour earlier decided what the whole house played.

        Every place a key action becomes a decision asks this first: a press, a completed number, a
        hold, a step. Keys other than presets cannot arrive while the house is off (a box forwards
        them only to a master, and none runs), but a gesture begun before the switch went off can
        still complete after it.
        """
        if self._on:
            return False
        self.log("dial", f"{self._name(device_id)}: {what} ignored, the house is switched off")
        return True

    def _a_press(self, device_id: str, press: Press) -> None:
        """One press, decided: a digit for the house, or a box asking to be let into the zone."""
        if self._ignored_while_off(device_id, f"preset {press.preset_id}"):
            return
        if press.asked.asleep and device_id in self._out_of_multiroom:
            self._switched_back_on(device_id)
        if not press.asked.may_choose_the_channel:
            # Asleep, by construction: that is the only answer that gets here. The press is what
            # makes it a member, rather than the nowPlayingUpdated it sends when it has started
            # its OWN station - which is 0.17 to 4.45 s later and is the sound the person did not
            # want (measured 2026-09-08, three wakes). A pass is asked for because nothing else
            # will: the box has said nothing a pass reacts to.
            self.policy.woke(device_id, at=press.pressed_at)
            self.log("dial", f"{self._name(device_id)} woke on {press.preset_id}: joining the zone")
            self._wanted.set()
            self._a_wake_ends_the_pause(device_id)
            return
        ignored = self._a_digit(
            device_id, str(press.preset_id), pressed_at=press.pressed_at, released_at=press.released_at
        )
        if ignored is None or not press.asked.asleep:
            return
        # The same press, down the other branch: a box switched on resumes whatever it had last,
        # and that need not be one of its six presets - it reports such a selection as preset 0,
        # measured in the flat 2026-09-20 at 08:10 where the box had the zone's own stream from
        # before the master let it go. The digit is unusable, so no number will ever complete to
        # mark the wake, and without this the strongest evidence there is - somebody pressed a
        # key - is thrown away and the box waits for a source frame that may never come.
        self.policy.woke(device_id, at=press.pressed_at)
        self.log("dial", f"{self._name(device_id)} woke on no preset of its own: joining the zone")
        self._wanted.set()

    def _switched_back_on(self, device_id: str) -> None:
        """A box that is out of multiroom was switched on: it is back in (user, 2026-09-24 14:20).

        The way back cannot be a key. A box that is really released reports its keys only as
        anonymous touches (measured 2026-09-24), so it can never say that a thumb was held - but a
        wake it can say, and somebody switching a box on wants to hear the house. Only the flag is
        cleared here; the press itself then goes on to be the wake it is.

        Our own ``/select`` wakes a released box too, with frames of exactly this shape. It never
        gets here, because each one is claimed as our echo before it can become a press
        (``_select_on_its_own``).
        """
        self._out_of_multiroom.discard(device_id)
        self._queue_the_state()
        self.log("zone", f"{self._name(device_id)} was switched on: back into multiroom")

    def _may_choose_the_channel(self, device_id: str) -> bool:
        """Whether a press from this box may set the channel for the whole house.

        A box that is WAKING chooses only while nothing is playing (user, 2026-09-07). Waking and
        pressing a preset are the same thing on the wire - both are a selection out of standby
        with a user activity behind it - so one rule has to serve both, and the two halves of it
        are the two rooms it happens in. In a quiet flat the box somebody switched on is the only
        box saying anything, and what it names is what the house should play. In a flat already
        playing, the design says a waking box joins the running channel (Phase 1, Membership), and
        a POWER-on in Room6 must not move three other rooms to whatever Room6 last had.

        The cost is named rather than hidden: a preset pressed at a sleeping box while the house
        plays joins the zone instead of choosing, and the same press once the box is awake dials.
        """
        if not self.policy.is_asleep(device_id):
            return True
        master = self.master
        return master is None or master.station is None

    def _a_digit(self, device_id: str, digit: str, *, pressed_at: float, released_at: float) -> DigitIgnored | None:
        """One preset press: a calibration sample while one is running, a dialled digit otherwise.

        A press from a box that is not the one being calibrated is dropped rather than dialled. A
        channel change in the middle of a measurement would be confusing in both rooms, and the
        measurement is over in seconds.

        It answers what the dialler could not use, because that is the one case where nothing else
        will speak for the press: a number completing is what marks a waking box as a member, and
        a digit no preset key can press completes nothing. A calibration sample answers nothing
        either way - the person is standing at the box being measured, and a press there is not a
        box asking to be taken into the zone.

        **The two moments are not interchangeable, and both are real.** The window for the next
        key is armed at the RELEASE of this one (user, 2026-09-21), because a window armed at the
        press charges a person for however long their thumb rests on the key: a measured 0.645 s
        between two presses in the flat is only about 0.31 s of idle time, and a 0.6 s window split
        the number anyway. The calibration is handed both, because what it measures is that same
        idle time - the gap from one key coming up to the next going down.
        """
        if self._calibration.is_running():
            if not self._calibration.press(device_id, pressed_at=pressed_at, released_at=released_at):
                self.log("dial", f"{self._name(device_id)} pressed {digit} while another box is calibrating")
            self._dialled.set()
            return None
        # A digit is not a step key, so it breaks a half-finished gesture: the four presses have
        # to be consecutive or a person who dials mid-thought loses the next key they press.
        self._gesture.forget(device_id)
        ignored = self._dialler.digit(device_id, digit, at=released_at)
        if ignored is None:
            # One line per DIGIT and not only per completed number, because the number is the one
            # thing that cannot say which half went wrong. Measured in the flat 2026-09-21: the
            # house read the four-digit 1111 out of a burst the master had only three forwarded
            # selects for, and nothing recorded whether a press had reached the dialler twice or a
            # forward had been dropped - the only line either way was the number it ended in.
            self.log("dial", f"{self._name(device_id)}: pressed {digit}")
        else:
            # The dialler said this itself until narration came out of ``domain``. The text is
            # its own, word for word, and so is the moment it is written: before the worker is
            # woken, which is where the old call sat.
            self.log("dial", ignored.said)
        self._dialled.set()
        return ignored

    def _earliest_deadline(self) -> float | None:
        """The nearest of the four things this loop waits for, or nothing while it waits for none.

        Two of them are not waiting for another frame to arrive, which is why they are deadlines at
        all. A key still DOWN is one: a box sends nothing while a key is held, so the moment a
        press becomes a hold is a moment nothing announces. An unconfirmed SELECTION is the other:
        our own voice coming back is a frame the box never follows with anything, and without a
        deadline it would sit in the table until that box next spoke - two and a half minutes, in
        the first live run.
        """
        pending = [
            when
            for when in (
                self._dialler.deadline(still_pressing=self._presses.pending, still_stepping=self._stepping),
                self._calibration.deadline(),
                self._longpresses.deadline(),
                self._presses.deadline(),
            )
            if when is not None
        ]
        return min(pending) if pending else None

    def _settle_the_dial_numbers(self) -> None:
        """Hand the dialler and the hold rule their new numbers, but never while somebody is mid-gesture.

        The dialler reads its window at every deadline check, so a window changed while a number
        is being typed would move that number's deadline under the person typing it. Nothing is
        pending exactly when the deadlines the dialling loop waits for are all absent, and the loop
        calls this each time it goes idle - which is why a preference taken in wakes it.

        Its callers call it only when nothing is pending: the dialling loop from its idle branch,
        and the start-up before any worker runs. The deadline check below cannot fire under either
        of them, and removing it changes no test for that reason. It is kept as the invariant
        written where the hand-over happens, so that a caller added later - one called on every
        turn, say - is refused mid-gesture here rather than moving a deadline under somebody's
        thumb.
        """
        if self._dial_numbers_wanted is None or self._earliest_deadline() is not None:
            return
        window_s, hold_s = self._dial_numbers_wanted
        self._dial_numbers_wanted = None
        self._the_window_is_now(window_s)
        self._the_hold_is_now(hold_s)

    def _stepping(self, device_id: str) -> bool:
        """Whether a step key on that box is still down and may yet become a hold."""
        return any(self._longpresses.undecided(device_id, key) for key in STEP_OF)

    async def _tell_the_house_a_calibration_began(self) -> None:
        """Say it the only way a flat with no screen can hear: the playing channel starts again.

        The break in the music IS the message - there is nothing else to say it with, and it needs
        no machinery of its own, being the call a channel change already makes.
        """
        if not self._calibration.needs_announcing():
            return
        self._calibration.announced()
        async with self._lock:
            master = self.master
            if master is not None:
                await self._play_the_channel(master)

    async def _read_the_calibration(self, *, at: float) -> None:
        """End a calibration whose quiet is up, and take the number if it produced one.

        The channel starts again whichever way it went, because the person is standing there
        waiting to hear that it is over, and a refusal they cannot hear is a refusal they will
        answer by pressing more.

        A calibration is ALL OR NOTHING: both numbers go to the store in ONE write, which the store
        keeps in one transaction, so a refusal of either stores neither. The person pressed once for
        both, and a window kept without the hold it was measured with is a calibration nobody made.
        The one write is also asked for before anything is awaited: the store queues a write the
        moment it is asked and keeps it whoever stops waiting, so a stop that cancels this worker
        right after the last press still stores the calibration whole.

        A database that refuses the write, or the read-back, is said once and costs nothing else:
        the channel still starts again. Let through, the refusal would end this worker, and with it
        the whole service - the house stood down because somebody pressed four keys. The two
        failures are said apart because they leave the house in different places
        (:meth:`_keep_the_calibration`).
        """
        deadline = self._calibration.deadline()
        if deadline is None or deadline > at:
            return
        result = self._calibration.finish(at=at)
        self.log("dial", f"calibration: {result.said}")
        measured = {
            name: value
            for name, value in ((PreferenceName.WINDOW, result.window_s), (PreferenceName.HOLD, result.hold_s))
            if value is not None
        }
        if measured:
            await self._keep_the_calibration(self.store.set_preferences(measured, source=PreferenceSource.CALIBRATION))
        async with self._lock:
            master = self.master
            if master is not None:
                await self._play_the_channel(master)

    async def _keep_the_calibration(self, written: Awaitable[None]) -> None:
        """Wait for the calibration's one write, then run on what the database now holds.

        Read back rather than applied from what was measured: what the service runs on is then
        exactly what the database holds, and what a restart will read.

        Each failure is said as what it left behind. A refused write stored nothing - the write is
        all or nothing - so the house keeps the numbers it had. A read-back that fails comes AFTER
        a write that landed: the calibration is stored, and the preference watch takes it in at its
        next read that works, so saying "not stored" there would send somebody looking for a
        calibration the database already holds.
        """
        try:
            await written
        except StoreError as exc:
            self.log(ERROR_KIND, f"calibration: not stored, so the house keeps the numbers it had: {exc}")
            return
        try:
            rows = await self.store.load_preferences()
        except StoreError as exc:
            self.log(
                ERROR_KIND,
                f"calibration: stored, but not read back ({exc}); the house takes it in at its next preference read",
            )
            return
        self._take_the_preferences(rows)

    async def _dialled_number(self, device_id: str, number: str, *, direction: int = 1) -> None:
        """One completed number: the channel for the WHOLE zone, or nothing at all.

        A number that is not in the list does nothing and says so, which is the design's rule and
        what makes a mistyped sequence harmless - wait a second, nothing happened, start again.
        Without a display that is the friendliest error handling available.

        A library number goes on in a task of its own (``_dial_the_library_soon``): its station is
        asked for audio first, which takes up to ``library.no_audio_s`` a station, and the dialling
        loop must not be blind to every other deadline meanwhile.
        """
        if self._ignored_while_off(device_id, f"the number {number}"):
            return
        dial = replace(self._a_dial(device_id, number), direction=direction)
        if reserved_for_the_library(number):
            self._dial_the_library_soon(dial)
            return
        channel = self._channels.by_number(number)
        if channel is None:
            self.log("dial", f"{self._name(device_id)} dialled {number}: no such channel, doing nothing")
            return
        if self._refused_on_its_own(device_id, channel):
            # Before the number is a wish: a library station the box is still asking for stays its latest.
            return
        await self._dialled_house_number(dial, channel)

    def _refused_on_its_own(self, device_id: str, channel: Channel) -> bool:
        """Whether ``channel`` cannot be played on that box because it is out of multiroom; said when so.

        MPD has ONE output, which every MPD channel names: the box would get whatever the house
        hears under this channel's name, and loading this channel would move the whole house.
        """
        if channel.kind is not ChannelKind.MPD or device_id not in self._out_of_multiroom:
            return False
        self.log(
            "dial",
            f"{self._name(device_id)} is out of multiroom: channel {channel.number} {channel.name} is not played "
            "on it, because an MPD channel plays for the whole house",
        )
        return True

    def _a_dial(self, device_id: str | None, number: str, *, asked_by: str | None = None) -> Dial:
        """The next number to complete, with the ticket that orders it among the others."""
        self._dials_asked += 1
        return Dial(
            device_id=device_id,
            number=number,
            ticket=self._dials_asked,
            audience=self._audience_of(device_id),
            asked_by=asked_by,
        )

    def _who_dialled(self, dial: Dial) -> str:
        """Who asked for ``dial``, for a log line: the box, or the browser on the page."""
        return self._who(dial.device_id, peer=dial.asked_by)

    async def _dialled_house_number(self, dial: Dial, channel: Channel) -> PlayAnswer:
        """A number of the house's own list: nothing is asked of its station, so it is booked at once."""
        self._note_for_the_page(dial, channel.name)
        self._a_number_named(dial.ticket, audience=dial.audience, heading_for=None)
        self.log("dial", f"{self._who_dialled(dial)} dialled {dial.number}: {channel.name}")
        return await self._book_and_start(dial, channel)

    def _note_for_the_page(self, dial: Dial, name: str) -> None:
        """Note what a play or step of the page turned out to ask for; a number from a speaker has no such note."""
        if (wait := self._page_waits.get(dial.ticket)) is not None:
            wait.number, wait.name = dial.number, name

    def _channel_the_page_waits_for(self) -> Channel | None:
        """The house channel the page's latest wish is about to book, or None when no such one waits."""
        wait = self._page_waits.get(self._dial_named_at.get(None, 0))
        return None if wait is None else self._channels.by_number(wait.number)

    def _overtaken(self, dial: Dial) -> bool:
        """Whether a later number for the same audience named a channel already; said once when it did."""
        if self._dial_named_at.get(dial.audience, 0) <= dial.ticket:
            return False
        # A step of the page has no number until it knows where it leads.
        did = f"dialled {dial.number}" if dial.number else "stepped"
        self.log("dial", f"{self._who_dialled(dial)} {did}: a later number came first; not playing it")
        return True

    def _stopped_since(self, dial: Dial) -> bool:
        """Whether the page's pause or power off came after this play or step of the page.

        A number from a speaker is never ended by it: a key asks what the service has acted on.
        """
        return dial.device_id is None and dial.ticket < self._page_off_at

    def _ended(self, dial: Dial) -> PlayOutcome | None:
        """What ended a dial before it was booked, or None while it still stands.

        Asked after every wait on the way to the booking. The page's pause or power off goes before
        a later number: the person who tapped it is told of that.
        """
        if self._stopped_since(dial):
            return PlayOutcome.STOPPED
        return PlayOutcome.OVERTAKEN if self._overtaken(dial) else None

    def _ended_for_the_page(self, dial: Dial) -> PlayOutcome | None:
        """The same at a wait only the page's dials are ended at; a key's number goes on past it."""
        return self._ended(dial) if dial.device_id is None else None

    def _dial_the_library_soon(self, dial: Dial) -> None:
        """Resolve, ask and book a library number WITHOUT making the next number wait for it.

        Kept with the channel starts, so a stop ends it the way it ends them, and anything it raises
        is said in one line.
        """
        task = asyncio.create_task(self._dialled_library_number(dial))
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(self._say_if_it_failed(f"the dialled library number {dial.number}"))

    async def _dialled_library_number(self, dial: Dial) -> PlayAnswer | None:
        """A library number: the station it names, heard and booked; None when it names none."""
        said = f"{self._who_dialled(dial)} dialled {dial.number}"
        pick = await self._library_number_named(dial.number, said=said, ticket=dial.ticket, audience=dial.audience)
        return None if pick is None else await self._hear_and_book(dial, pick)

    async def _hear_and_book(self, dial: Dial, pick: LibraryPick) -> PlayAnswer:
        """The station that gives audio, booked only if nothing came first meanwhile.

        The station is asked before it is booked, so two things can have happened while it was
        asked, and either one means it is not booked: a later number for the same audience that
        names a channel completed (the later wish), or the switch went off (off is hands-off, and
        nothing pressed is booked for the next switch-on). A key asks what the service has acted on
        (``_ignored_while_off``); the page asks the switch row, because it is told the row's word and
        the service follows it up to ``switch.poll_s`` later.
        """
        name = pick.station.name
        try:
            channel = await self._heard(dial, pick)
            if isinstance(channel, PlayOutcome):
                return PlayAnswer(outcome=channel, number=dial.number, name=name)
            # Read before the tickets are compared, so that nothing waits between that and the booking.
            row_went_off = dial.device_id is None and not dial.switch_on and not await self.switch.is_on()
            if (ended := self._ended(dial)) is not None:
                return PlayAnswer(outcome=ended, number=dial.number, name=name)
            if row_went_off or (
                dial.device_id is not None and self._ignored_while_off(dial.device_id, f"the number {dial.number}")
            ):
                return PlayAnswer(outcome=PlayOutcome.SWITCHED_OFF, number=dial.number, name=name)
            booked = await self._book_and_start(dial, channel)
            # A retired station's own number names the first of its shelf now, which is another
            # station just as a fallback is; a short rank names whatever stands there, its own.
            instead = channel.number != pick.permanent or pick.why is PickReason.RETIRED_TO_TOP
            return replace(booked, instead=instead)
        finally:
            if self._dial_named_at.get(dial.audience) == dial.ticket:
                self._heading_for.pop(dial.audience, None)

    async def _heard(self, dial: Dial, pick: LibraryPick) -> Channel | PlayOutcome:
        """The station that gives audio for ``dial``, or what came of it without one.

        A key's asking runs to its end. The page's is cancelled by a later wish or an Off
        (``_end_page_waits``), and is asked here once more whether it still stands, because an HTTP
        client can lose a cancel that lands while it connects.
        """
        heard = await self._a_station_that_gives_audio(
            pick,
            said=f"{self._who_dialled(dial)} dialled {dial.number}",
            otherwise="leaving the zone as it was",
            direction=dial.direction,
        )
        return self._ended_for_the_page(dial) or heard or PlayOutcome.NO_AUDIO

    async def _book_and_start(self, dial: Dial, channel: Channel) -> PlayAnswer:
        """Book a completed number, and start its channel when the zone is not on it already."""
        master = await self._book_the_dialled_number(dial, channel)
        if isinstance(master, PlayOutcome):
            return PlayAnswer(outcome=master, number=dial.number, name=channel.name)
        if master is not None:
            # OUTSIDE the lock, and dispatched rather than awaited. Holding the pass lock across
            # a station start makes press N wait for press N-1, which is the one thing
            # ``ZoneMaster.play`` was written not to do; awaiting it here makes the dialling loop
            # blind to every other deadline while it fetches. Both were measured in the flat on
            # 2026-09-20 as a key acting 4.67 s after its window (OPEN-WORK rank 172).
            self._start_the_channel_soon(master, channel)
        waiting_for = self._why_nobody_hears_the_house()
        outcome = PlayOutcome.PLAYING if waiting_for is None else PlayOutcome.WAITING
        # Last, once the number is saved: a house that comes on must not come on without it.
        switched_on = dial.switch_on and await self._switched_on_by_the_page(dial)
        return PlayAnswer(
            outcome=outcome, number=channel.number, name=channel.name, switched_on=switched_on, waiting_for=waiting_for
        )

    async def _switched_on_by_the_page(self, dial: Dial) -> bool:
        """Write the switch row on; say whether it moved. The service acts on the row at its next poll."""
        switched = await self.store.set_switch(on=True)
        if switched:
            self.log("switch", f"{self._who_dialled(dial)} switched the house on")
        return switched

    async def _book_the_dialled_number(self, dial: Dial, channel: Channel) -> ZoneMasterPort | PlayOutcome | None:
        """Everything a completed number changes here, under the lock and waiting on no server but one.

        The one is the box's own: a box out of multiroom dials for itself, and the ``/select`` that
        plays the channel on it is sent and answered under the lock (``_dialled_on_its_own``). Its
        location is completed without waiting for the registry, so nothing else is awaited here.

        Returns the master when the channel still has to be STARTED, and None when it does not -
        the box is out of multiroom and dials only for itself, nobody is holding the house, the
        zone is empty, or the zone is already on that channel. Split out so that the lock covers
        the bookkeeping and nothing else: the start that follows waits on somebody else's server.

        A play or step of the page also waits for the lock and for the save. Ended before it has
        the lock, it is cancelled there (``_end_page_waits``); from then on it is finished. One the
        page's Off ends during the save is put back, so the house comes back on as it was switched
        off, and so is one whose save fails; nothing else writes the number under this lock.
        """
        async with self._lock:
            if (ended := self._ended_for_the_page(dial)) is not None:
                return ended
            self._page_waits.pop(dial.ticket, None)  # from here on it is finished, not cut short
            was_on = (self._channel, self._library_channel)
            if dial.device_id is not None and dial.device_id in self._out_of_multiroom:
                await self._dialled_on_its_own(dial.device_id, channel)
                return None
            # Everything the check above decides is done before the first await: the reader does
            # not take this lock, and a double thumbs down read while the save was on its way
            # would otherwise take the box out between the check and the mark that takes it in.
            # The station a library number named when it was dialled, heard; the pass plays this one.
            self._now_on(dial.number, heard=channel)
            saved = self._write_the_state()
            if dial.device_id is not None:
                self._take_in_the_box_that_dialled(dial.device_id)
            # Every completed number asks for a pass, whether or not it starts anything here. A
            # zone that is still empty is left alone on purpose one branch down, and _take_in also
            # declines to start a station while a number is open - so without this the box that
            # dialled would wait for some unrelated event to bring a pass around.
            self._wanted.set()
            await self._saved_or_put_back(saved, dial, was_on)
            if self._stopped_since(dial):
                self._now_on(was_on[0], heard=was_on[1])
                await self._write_the_state()
                return PlayOutcome.STOPPED
            await self._end_the_pause(number=channel.number, why=f"{self._who_dialled(dial)} dialled {dial.number}")
            return self._master_to_start(dial, channel)

    async def _saved_or_put_back(
        self, saved: asyncio.Future[None], dial: Dial, was_on: tuple[str | None, Channel | None]
    ) -> None:
        """Wait for the save of a booked number; when it fails, put the number before it back and raise on.

        The number is in the state before its save is out, so that every save queued meanwhile
        carries it. One of those may have been taken where this one failed, and the failed one may
        have arrived all the same, so the number put back is saved behind them; a failure of THAT
        is said and nothing waits for it. The box that dialled stays taken in: it is awake, and it
        follows what the house plays.
        """
        try:
            await saved
        except Exception as exc:
            self._now_on(was_on[0], heard=was_on[1])
            self._queue_the_state()
            self.log(
                ERROR_KIND,
                f"{self._who_dialled(dial)} dialled {dial.number}: not booked, its save failed"
                f" ({type(exc).__name__}: {exc})",
            )
            raise

    def _master_to_start(self, dial: Dial, channel: Channel) -> ZoneMasterPort | None:
        """The master a booked channel still has to be started on, or None when there is nothing to start."""
        master = self.master
        if master is None:
            # The switch is on but no pass has built the zone yet - it has only just come on,
            # or a port is busy - so there is nothing to switch. The number is booked above,
            # and the pass that builds the zone starts it. (With the switch OFF a pressed number
            # never gets here: _ignored_while_off drops it first. One from the web page does,
            # and switches the house on right after this.)
            return None
        if not master.slaves:
            # The same reason one line up, for the case that actually happens: a box WAKING
            # dials before any pass has taken it in, so the zone is still empty. Starting the
            # station here breaks the rule _play_the_channel states - a zone nobody is in must
            # not pull a radio station - and the pass then stops it again as "nothing left in
            # the zone". Measured in the flat 2026-09-08 02:09: one channel fetched three
            # times in 3.7 s when two boxes were switched on three seconds apart. The churn is
            # audible through _may_choose_the_channel, which lets a waking box pick the
            # channel only while master.station is None: every stop reopened that door, so the
            # second box's wake was read as a channel change too, and the box already in the
            # zone was stopped on one stream and re-buffered onto the next. The number is
            # remembered above, and _take_in starts it once, when there is somebody to hear it.
            return None
        if master.station is not None and self._channel_of_the_zone() == channel.number:
            # Dialling the channel that is already playing is not a change. Without this, an
            # awake box pressing the preset it is already listening to restarts the stream and
            # stumbles every room in the house.
            #
            # By NUMBER, and that is the whole rule rather than a tidier spelling of the
            # same one. This compared the station's URL against the channel's until
            # 2026-09-21, and every MPD channel names the same ``httpd`` output - so it
            # read a move from one audiobook to the next as the same channel pressed twice
            # and did nothing, while still writing the new number into the house state in
            # the store. Eleven dials in the flat that night: every MPD-to-MPD one refused,
            # and the only way through was a radio channel in between. The CHANNEL's number,
            # not the dialled one: a library station plays under its permanent number, so
            # its short rank and its own number are one channel.
            self.log("dial", f"{self._who_dialled(dial)} dialled {dial.number}: already playing it")
            return None
        return master

    def _take_in_the_box_that_dialled(self, device_id: str) -> None:
        """A box that dialled belongs in the zone from now, awake or asleep.

        It is deliberately HERE rather than at the press, and that half is unchanged: the channel
        is only known once the number is complete. Marking at the press instead would let a pass
        take the box in first and start the house on the REMEMBERED channel, and the dial
        completing a moment later would move every box to the dialled one, which costs each of
        them a stop and a re-buffer of 3.5 to 4 s (``master.slave_left``, measured 2026-09-08).
        The window this waits out is the dialling window, at most two seconds.

        **An AWAKE box is taken in too** (user, 2026-09-20; this used to return early on one that
        was not asleep). The dial reaches us from the box's own ``nowSelectionUpdated``, so by the
        time we act it is ALREADY playing that station on its own. The choice was therefore never
        between playing and staying silent - it was between playing in step with the house and
        playing alone, and alone is what a listener hears as an echo from the next room. Measured
        in the flat that morning: an awake box dialled, every OTHER room moved to its station, and
        the room whose button had been pressed stayed outside on its own copy.

        This does not reopen the churn that the empty-zone rule in :meth:`_dialled_number` guards
        (one station fetched three times in 3.7 s). The mark happens BEFORE the pass, so the pass
        takes the box in and starts the station once, instead of a station being started into a
        zone nobody is in and stopped again.
        """
        self.policy.woke(device_id, at=time.time())

    async def _a_held_key(self, device_id: str, hold: Hold) -> None:
        """A key still down when the hold threshold passed, acted on at that moment.

        Said out loud first, because a held key and a tapped one produce the same line further
        down and a live run has to be able to tell which gesture the house read.

        A held STEP key on an MPD channel moves by DIRECTORY rather than by file (OPEN-WORK rank
        11, decisions D, G, H); on a station there are no directories, and it does what a tap does
        (decision F), because a held key doing nothing would read as a remote that missed the
        press. What it must not do is act TWICE -
        the press collected a step on its way down - so what was collected is dropped and this one
        action replaces it. It cannot have acted already: a step waits while its key is undecided
        (``_stepping``), because the dialling window can close before the threshold does. The
        gesture run is broken for the same reason: four alternating presses are a calibration only
        while all four are taps.
        """
        if self._ignored_while_off(device_id, f"holding {hold.key}"):
            return
        self.log("dial", f"{self._name(device_id)} held {hold.key} for {hold.seconds:.1f} s")
        if hold.key in ROTATION_OF:
            # A held thumb is the rotation (user, 2026-09-25): a hold cannot happen by brushing a
            # key, which is what took channels out by accident when a single tap did this.
            await self._thumbed(device_id, in_rotation=ROTATION_OF[hold.key])
            return
        if hold.key not in STEP_OF:
            return
        self._dialler.forget_steps(device_id)
        self._gesture.forget(device_id)
        await self._stepped(device_id, STEP_OF[hold.key], held=True)

    def _thumb_tapped(self, device_id: str, key: str, *, pressed_at: float, released_at: float) -> None:
        """A thumb tapped once hands this box the house volume; tapped twice, it moves the box in or out.

        The user's split of 2026-09-25, made so that one stray touch can no longer change the
        rotation or the group. Either thumb serves for the volume: the remote cannot send two keys
        at once (OPEN-WORK rank 191), so the thumb comes first and the volume keys follow it.

        The single tap opens the window at once rather than once the double tap has been ruled
        out, because the first volume report arrives 0.22 to 0.55 s after the thumb comes up -
        inside any dialling window. A second tap therefore closes it again before it acts.
        """
        name, verb = self._name(device_id), "up" if ROTATION_OF[key] else "down"
        if self._dialler.thumb(device_id, key, pressed_at=pressed_at, released_at=released_at) == 1:
            self.log("dial", f"{name} thumbed {verb} once")
            if device_id in self._joined:
                self._house_volume.open(device_id, at=released_at)
                self.log("volume", f"{name}: the volume keys set the whole house now")
            return
        self._house_volume.close(device_id)
        self._in_or_out(device_id, key, said=f"{name} thumbed {verb} twice")

    def _in_or_out(self, device_id: str, key: str, *, said: str) -> None:
        """A double-tapped thumb switches THIS box into or out of multiroom.

        The user's gesture of 2026-09-08 was a hold; since 2026-09-25 it is a double tap, and the
        hold is the rotation. Up is in and down is out, which is the rotation's meaning of the same
        two keys carried over: a thumbs down is always less of this, a thumbs up more of it. At a
        box already in, a double thumbs up is said and left alone.

        Only the flag is set here. It is read by ``_who_belongs`` on the next pass, which is the one
        place membership is decided and the only place allowed to talk to a speaker - so a box on
        its way out is let go there, and handed the channel it was hearing, rather than from the
        reader.
        """
        wants_in = ROTATION_OF[key]
        was_out = device_id in self._out_of_multiroom
        if wants_in != was_out:
            self.log("zone", f"{said}: it is already {'in' if wants_in else 'out of'} multiroom")
            return
        if wants_in:
            self._out_of_multiroom.discard(device_id)
            self.log("zone", f"{said}: back into multiroom")
        else:
            self._out_of_multiroom.add(device_id)
            self.log("zone", f"{said}: out of multiroom, on its own from here")
        self._queue_the_state()
        self._wanted.set()

    async def _stepped(self, device_id: str, steps: int, *, held: bool = False) -> None:
        """Next or previous, by however many presses were collected into one jump.

        It steps the ROTATION in dialling order and wraps, so a listener can never get stuck at an
        end and a channel a thumbs down took out is passed over.

        **The button stays in the world it was pressed in**, and there are two of them now. On a
        channel that is a stored MPD playlist the key means the next FILE, which is what somebody
        listening to an audiobook means by it and the only reading that makes the key usable
        there; on every other kind it means the next channel. The branch is deliberately the
        FIRST thing here, because everything below it is about the rotation and none of it applies.
        """
        if self._ignored_while_off(device_id, "a step"):
            return
        led_to = await self._where_a_step_leads(device_id, steps, held=held)
        if isinstance(led_to, str):
            await self._dialled_number(device_id, led_to, direction=fallback_direction(steps))

    async def _where_a_step_leads(
        self, device_id: str | None, steps: int, *, held: bool = False, dial: Dial | None = None
    ) -> str | PlayAnswer:
        """The number a step asks for, which is then dialled like any other; or what came of it when it asks for none.

        Nothing is booked here, so a caller may mark the number before anything else reads where
        the house is going. Two steps ask for no number: the one that moved inside an MPD channel,
        which has happened when this returns, and the one with nowhere to go. ``dial`` is the page's
        step, whose place among the wishes was taken at the tap.
        """
        # From what is PLAYING rather than from what was dialled: nothing has been dialled on a
        # fresh start, and the zone is on the lowest channel there is rather than on nothing.
        playing = self._channel_about_to_play(dial) or self._the_channel_to_play()
        who = self._who(device_id) if dial is None else self._who_dialled(dial)
        shelf_from = self._library_number_to_step_from(playing, audience=self._audience_of(device_id))
        if shelf_from is not None:
            return await self._step_the_shelf(who, shelf_from, steps)
        if playing is not None and playing.kind is ChannelKind.MPD:
            return await self._step_inside(who, playing, steps, by_directory=held, dial=dial)
        rotation = self._channels.rotation_numbers()
        moved = self._channels.step(playing.number if playing is not None else None, steps)
        if moved is None or len(rotation) < MIN_CHANNELS_TO_STEP:
            number = playing.number if playing is not None else self._channel or ""
            return self._nowhere_to_step(who, steps, number=number, name=playing.name if playing else None)
        was = playing.number if playing is not None else "nothing"
        self.log("dial", f"{who} stepped {steps:+d}: {was} to {moved}")
        return moved

    def _channel_about_to_play(self, dial: Dial | None) -> Channel | None:
        """The channel a page's play still waits to book, when a step moves on from there; else None.

        The page's step always does: it is about to overtake that play. A key does only for an MPD
        channel, where it moves a file inside the channel and overtakes nothing.
        """
        waits = self._channel_the_page_waits_for()
        if dial is not None or waits is None:
            return waits
        return waits if waits.kind is ChannelKind.MPD else None

    def _nowhere_to_step(self, who: str, steps: int, *, number: str, name: str | None) -> PlayAnswer:
        """A step with nothing to step to, said once: the house stays on ``number``."""
        self.log("dial", f"{who} stepped {steps:+d}: there is nowhere to step to")
        return PlayAnswer(outcome=PlayOutcome.NOWHERE, number=number, name=name)

    def _library_number_to_step_from(self, playing: Channel | None, *, audience: str | None) -> str | None:
        """The library number a step moves along the shelf from, or None when the house is not on one.

        Where the step's ``audience`` is GOING first: a library station still being asked for
        audio is where its previous step or dial is taking it. Then the library station playing,
        and then a library number whose shelf gave no audio, which still names a shelf to step along.
        """
        heading = self._heading_for.get(audience)
        if heading is not None:
            return heading
        if playing is not None:
            return playing.number if reserved_for_the_library(playing.number) else None
        if self._channel is not None and reserved_for_the_library(self._channel):
            return self._channel
        return None

    async def _step_the_shelf(self, who: str, number: str, steps: int) -> str | PlayAnswer:
        """Next or previous on a library station: the station ``steps`` along its shelf, by its own number.

        The shelf is the one the playing station's permanent number names, in shelf order and
        wrapping, so a listener cannot get stuck at an end. A held key steps the same way: a shelf
        has no directories. The step dials the station's PERMANENT number, which goes the way every
        library number goes - asked for audio first, and on to the next one when it gives none. A
        station playing on a shelf it no longer stands on steps from that shelf's #1.
        """
        current = await self._library_pick(number, why=f"{who} stepped {steps:+d}")
        moved = None if current is None else await self._shelf_step(current, after=current.station.id, steps=steps)
        if current is None or moved is None or moved.station.id == current.station.id:
            here = None if current is None else current.station.name
            return self._nowhere_to_step(who, steps, number=number, name=here)
        self.log("dial", f"{who} stepped {steps:+d}: {number} to {moved.permanent}")
        return moved.permanent

    async def _step_inside(
        self, who: str, channel: Channel, steps: int, *, by_directory: bool, dial: Dial | None
    ) -> PlayAnswer:
        """Page through the files of the MPD channel the zone is on, without changing the channel.

        Under the pass's lock, which is where every other speaker-facing thing this class does
        ends up: the same one connection carries the channel change, so two of these running at
        once would interleave their commands on it.

        Nothing about the ZONE changes - no station, no document, no speaker is sent anything -
        so this costs the rooms nothing at all. That is the whole reason the key can mean this
        here: a channel step costs every room 3.5 to 4 s of silence, and a file step costs none.

        The page's step (``dial``) may find that nobody is there to hear it, or that a later wish
        came first while it waited for the lock. Both are asked under the lock and before MPD is
        told anything: a file stepped past in an empty flat is a place in the book lost unheard.
        """
        unit = "directory" if by_directory else "file"
        said = f"{who} stepped {steps:+d} {unit} inside {channel.number}: {channel.name}"
        if dial is None:
            self.log("dial", said)
        async with self._lock:
            if dial is not None:
                # The zone's members, not the noted levels: a box switched off in its fade-in leaves its note.
                ended = self._ended(dial) or (None if self._joined else PlayOutcome.NOBODY)
                if ended is not None:
                    return PlayAnswer(outcome=ended, number=channel.number, name=channel.name)
                self._page_waits.pop(dial.ticket, None)  # as in _book_the_dialled_number
                self.log("dial", said)
            outcome = await self._step_inside_the_channel(
                channel, steps, by_directory=by_directory, only_to_another=dial is not None
            )
            if outcome is PlayOutcome.STEPPED:
                await self._end_the_pause(number=None, why=said)
        return PlayAnswer(outcome=outcome, number=channel.number, name=channel.name)

    async def _dialled_on_its_own(self, device_id: str, channel: Channel) -> None:
        """A box that is out of multiroom dials for itself and for nobody else.

        This is what switching one out is for: the house keeps playing what it was playing, and the
        room that stepped out still reaches every channel in the list - including the ones past the
        six a box can hold in its own presets, which is the whole reason the list is not six long.
        It needs no zone and no master stream, because the channel's url is the local service's own
        playback address.

        The house's remembered channel is deliberately NOT written. That number says what the ZONE
        is on, and a box that is not in the zone must not move it - otherwise a room on its own
        would decide what every other room hears at the next restart.

        Except an MPD channel, which is refused: MPD has one output, so the box could only be
        handed what the house hears, under another channel's name.
        """
        speaker = self._speakers.get(device_id)
        # Asked again under the lock: the box can have been switched out since it dialled.
        if speaker is None or self._refused_on_its_own(device_id, channel):
            return
        try:
            await self._select_on_its_own(device_id, speaker.ip, channel)
        except Exception as exc:  # noqa: BLE001 - the next press is the retry, so this must not raise
            self.log("dial", f"{speaker.name}: {channel.name} could not be started on it ({type(exc).__name__})")
            return
        self.log("dial", f"{speaker.name} is out of multiroom; playing {channel.name} on its own")
