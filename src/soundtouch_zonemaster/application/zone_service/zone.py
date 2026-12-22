"""The pass: make the zone look like what the policy says, and nothing else anywhere.

Sixth in the chain, and the heart of the service. Every event, every registry read and every flip
of the switch ends in the same question - who should be in the zone now - answered in one place
under one lock. There is no second path that joins or drops a speaker.

Nothing is taken from anybody. A box that stops being a member by itself is dropped WITHOUT being
sent anything, because the document that takes a box out of a zone is the one that puts it into
standby (E6). A box a person takes out of multiroom is the exception: it is released on the wire and
handed its channel. Only the switch and the end of the service dissolve, and those are deliberate.

The switch worker and the pass loop are here too, rather than with the run that starts them: what
they do is ask for a pass, and the reason the loop may come back unasked is a busy listening port,
which is this class's state.
"""

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Final

from ...domain import zonexml
from ...domain.browse import (
    PlayOutcome,
    SpeakerMode,
    SpeakerPower,
    SpeakerRefusal,
    SpeakerRefusedError,
    WaitReason,
    power_of,
)
from ...domain.channellist import reserved_for_the_library
from ...domain.enums import BoxKey, ChannelEnd, ChannelKind
from ...domain.logfn import ERROR_KIND
from ...domain.mpd import entry_after
from ...domain.playorder import directory_jump, play_order, without_videos
from ...domain.state import Place
from ...domain.station import StationRequest, speaker_location
from ..errors import MpdError, NotInMpdError, PortsBusyError, StoreError
from .constants import JOIN_RETRY_S, LEVEL_ASK_AGAIN_S, LEVEL_READ_BOUND_S, wait_for_the_next_pass_s
from .volume import VolumeGuard

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ...domain.channellist import Channel
    from ...domain.speakers import Speaker
    from ..ports import MpdControlPort, ZoneMasterPort

__all__ = ["POWER_ON_CHECK_S", "ZoneReconcile"]

POWER_ON_CHECK_S: Final = 8.0
"""How long a box the page switched on may still read STANDBY before the log says it did not come on.

A box woken by its POWER key names its own station in well under a second when it works; the
eight seconds leave room for a slow network and still put the line beside the request it is about.
"""

MPD_TIMEOUT_S = 5.0
"""How long MPD is given to take a channel before the pass gives up on it and plays anyway.

Bounded because the pass holds its lock across this call, which is the same reason every
call to a speaker under that lock is bounded: a daemon on a host that has gone away answers
neither yes nor no, and a pass that waits for it stops holding the house. Generous for what
it covers - a loopback exchange of three short lines - because being wrong the other way
costs a channel, and being wrong this way costs the zone."""
STAND_DOWN_SAVE_S = 3.0
"""How long the stand-down waits to write down where MPD had got to before it dissolves anyway.

The write is not given up: it stays queued, and the close still waits for it (within its own
bound). What is bounded is how long the SPEAKERS wait for it, because the dissolve comes after it,
and a database whose host vanished can hold a call for minutes where nothing on the loop reaches
it. A save takes milliseconds, so a wait of seconds already means the database is in trouble,
and three of them are short against the sixty seconds the house's unit gives a stop - of which
asking MPD where it had got to may already have spent up to ten before this (two exchanges of
``MPD_TIMEOUT_S`` each, on a directory channel), the dissolve after it may spend eight however many
boxes it cannot reach, since it tells them all at once, and the store's close ten more
(``STOP_BOUND_S`` in ``adapters/files/store_worker.py``, which does the sum)."""

OWN_SELECT_TAIL_S = 1.0
"""How long after one of our ``/select`` calls returns its echo may still arrive.

Measured 2026-09-24 on Room1: the selection landed before the call returned both times, and the
touch 41 ms and 398 ms after it - the second with the box just released, which is the case this
service creates. A second is 2.5 times the slow one. It only bounds how long a claim waits for an
echo that never comes; each claim hands over one frame and is then spent.
"""


class ZoneReconcile(VolumeGuard):
    """The zone, the one pass that changes it, and the two loops that ask for one."""

    _standing_down: ZoneMasterPort | None = None
    """The master a stand-down took away from ``master`` and has not finished with.

    ``master`` is cleared FIRST, so nothing a key press starts can find a zone that is being
    dissolved. That leaves the dying master held by nothing but the stand-down's own frame, and a
    stop that lands inside the dissolve - SIGINT right after ``switch off``, the deploy order - used
    to lose it there: the boxes not yet told stayed in a zone whose master had gone, and its four
    listeners stayed bound. Held here until it is down, the next stand-down (the service's own
    ``finally``) finishes the job instead of finding nothing to do.
    """

    async def _watch_the_switch(self) -> None:
        """Off stands the service down; on builds the zone again. Nothing else is touched."""
        async with contextlib.aclosing(self.switch.watch()) as switch:
            async for on in switch:
                self._on = on
                self._wanted.set()

    async def _reconcile_when_asked(self) -> None:
        """One pass at a time, and another as soon as anything happened while one was running."""
        while True:
            await self._wait_to_be_asked()
            self._wanted.clear()
            await self._reconcile()

    async def _wait_to_be_asked(self) -> None:
        """Wait for something to happen - or, while a port is busy, come back without being asked.

        A busy port is the one state nothing else reports a change out of: the switch has not moved,
        sleeping boxes say nothing, and the registry poll is half a minute away. Every other reason
        a pass is wanted arrives as an event, so this waits normally the rest of the time.
        """
        waiting_for = wait_for_the_next_pass_s(ports_busy=self._last_reported.ports_busy)
        if waiting_for is None:
            await self._wanted.wait()
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wanted.wait(), timeout=waiting_for)

    async def _reconcile(self) -> None:
        """Make the zone look like what the policy says. Every path ends here and nowhere else.

        The lock is what keeps two events from taking the same box on twice; it is held across
        calls to the speakers, which is why each of those has a timeout and a box that refuses is
        then left alone for a while.
        """
        # Before the lock, and before anything below can return: it only starts questions and
        # waits for none, and a box playing on its own wants its level with the house off too.
        self._ask_the_levels_nobody_reported()
        # Before the lock: it is the slow half (six HTTP reads of one box) and it only ever runs
        # while there is no list at all, so it must not hold up a pass that is holding the house.
        await self._seed_the_channels()
        async with self._lock:
            # FIRST in the pass, and that is a rule rather than an ordering. Two of the paths
            # below give the whole pass up - the switch off, a listening port held by somebody
            # else - and while this call stood under them a box whose mute outlived its join
            # stayed silently at zero until the house was switched on again or the service
            # restarted (measured 2026-09-18, OPEN-WORK rank 41). At the top, a return added
            # anywhere in this method is below it by construction, so the omission cannot be
            # written. It needs no zone and no master, which is what lets it be here at all.
            #
            # One path is still above it and RAISES rather than returns: a refused seeding ends
            # the pass loop and with it the service, and the start-up restore is what puts those
            # volumes back on the next run.
            await self._put_back_any_volume_we_took_away()
            believed = self._who_belongs()
            # Only when the registry has answered at least once. At start it may not have - the
            # neighbour is a container that can still be coming up - and target_members over no
            # speakers is an empty answer that would write the house out of the file, which is the
            # only memory a restart has.
            if self._speakers:
                await self._write_down(believed)
            if not self._on:
                # A house that is off asks for no port, so the last answer says nothing about now, and
                # nobody looked, so there is no line either.
                self._last_reported.ports_busy = False
                await self._stand_down()
                return
            try:
                master = await self._zone()
            except PortsBusyError as busy:
                # Costs this pass and nothing else. _wait_to_be_asked brings the next one back in
                # PORTS_BUSY_RETRY_S, so the retry is the loop itself and the observers, the registry
                # and the membership state all survive - which is what dying here destroyed
                # (measured in the flat 2026-09-07 22:07).
                self._note_the_ports(busy)
                return
            self._note_the_ports(None)
            await self._follow_a_move(master)
            await self._let_go(master, believed)
            await self._take_in(master, believed)
            self._ask_the_remembered_number_again_soon(believed)
            await self._put_back_what_the_zone_left_behind(master)
            if not self._joined:
                await master.stop_station()

    def _ask_the_remembered_number_again_soon(self, believed: frozenset[str]) -> None:
        """While a box belongs and the remembered library number found no audio, keep asking it.

        A start asks the remembered number once, and that asking often comes before the uplink or
        the router's DNS does after a power cut: without asking again the house would play nothing
        until somebody dials. So the pass that finds a box belonging starts ONE task that asks
        again, at most once per ``library.ask_again_s`` counted from the end of the last asking,
        and outside this pass and its lock, because one asking can take ``library.no_audio_s`` a
        station. It is kept with the channel starts, so a stop ends it the way it ends them.
        """
        if not believed or self._asking_again is not None or not self._remembered_but_unheard():
            return
        task = asyncio.create_task(self._ask_the_remembered_number_again())
        self._asking_again = task
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(self._say_if_it_failed("asking the remembered library number again"))

    def _remembered_but_unheard(self) -> bool:
        """Whether the house is on a library number whose station no asking in this run has heard."""
        return self._channel is not None and reserved_for_the_library(self._channel) and self._library_channel is None

    async def _ask_the_remembered_number_again(self) -> None:
        """Ask the remembered library number when due, until it is heard or nothing is left to ask it for.

        Nothing left is: the switch off, a box no longer belonging, or another number booked
        meanwhile. Each asking is one line per station asked (``_hear_the_remembered_number``),
        never a line per pass.
        """
        try:
            while True:
                await asyncio.sleep(self._until_the_remembered_number_is_due())
                number = self._channel
                if number is None or not (self._on and self._remembered_but_unheard() and self._who_belongs()):
                    return
                heard = await self._hear_the_remembered_number(number)
                if heard is not None:
                    await self._book_the_remembered_station(number, heard)
                    return
        finally:
            self._asking_again = None

    def _until_the_remembered_number_is_due(self) -> float:
        """How long until ``library.ask_again_s`` has passed since the last asking ended."""
        asked_at = self._remembered_asked_at
        if asked_at is None:
            return self.options.library_ask_again_s
        return max(0.0, asked_at + self.options.library_ask_again_s - time.monotonic())

    async def _book_the_remembered_station(self, number: str, heard: Channel) -> None:
        """Put the house on ``heard`` for ``number``, unless the asking was overtaken meanwhile.

        Overtaken is a number booked by a dial, the station already heard by another asking, or
        the switch off. Started at once when boxes are already in a zone that plays nothing; with
        nobody in it yet, the pass that takes the first box in starts it, as it does at a start.
        """
        async with self._lock:
            if self._channel != number or self._library_channel is not None or not self._on:
                return
            self._now_on(number, heard=heard)
            self._wanted.set()
            master = self.master
            if master is not None and master.slaves and master.station is None:
                self._start_the_channel_soon(master, heard)

    def _note_the_ports(self, busy: PortsBusyError | None) -> None:
        """Say it when the ports go busy and when they come back, and never in between.

        A pass runs about once a second, so a line per pass would be the same endless stream a
        reader has to scroll past to find a real fault. Only the two edges are news.
        """
        if (busy is not None) == self._last_reported.ports_busy:
            return
        self._last_reported.ports_busy = busy is not None
        if busy is None:
            self.log("master", "the ports are free again; taking the zone")
        else:
            self.log("master", f"a port is busy, so there is no zone this pass: {busy}")

    def _who_belongs(self) -> frozenset[str]:
        """The policy's answer right now, less the boxes somebody switched out by hand.

        The exclusion is taken off HERE and not inside the policy, because the policy decides from
        what the speakers said and nothing else, and a double-tapped thumb is a house setting like the
        switch. Taking it off at the one place the answer is formed makes the whole pass agree: the
        box is let go, it is not taken in again, and it is not written down as a member either.
        """
        return self.policy.target_members(list(self._speakers.values())) - self._out_of_multiroom

    def _why_nobody_hears_the_house(self) -> WaitReason | None:
        """None when a box is in the zone to stay, or on its way in: what makes a booked number heard.

        Otherwise why not. Not the same question as who belongs. A box the house has just let go
        belongs until it reports standby, and so does every box of a zone whose Off the service has
        seen and the next pass acts on. Neither hears a number booked now. And nobody does while the
        last pass found a port held by another program: there is no zone then, whoever is on. That
        reason comes first, because nothing a person does to a speaker helps before the port is free.
        """
        if self._last_reported.ports_busy:
            return WaitReason.ZONE_PORT_HELD
        hearing = {device_id for device_id in self._who_belongs() if not self.policy.is_let_go(device_id)}
        if not self._on:
            hearing -= self._joined.keys()
        if hearing:
            return None
        return WaitReason.NOT_IN_MULTIROOM if self._a_speaker_could_be_brought_in() else WaitReason.NO_SPEAKER

    def _a_speaker_could_be_brought_in(self) -> bool:
        """Whether a speaker is on outside the zone, to stay on, that the page may put into multiroom."""
        return any(
            self._power_for_the_page(device_id) is SpeakerPower.ON
            and device_id not in self._joined
            and not self.policy.is_let_go(device_id)
            and not self._is_protected(speaker)
            for device_id, speaker in self._speakers.items()
        )

    async def _follow_a_move(self, master: ZoneMasterPort) -> None:
        """Let go of a box that is on a new address, so it can be taken back at the new one.

        The zone holds a box by the address it joined at, and the observer does not: it asks the
        registry again on every attempt, so it follows a move by itself. Without this the member
        list the others hold names an address that is gone, and the dissolve goes there too - which
        leaves the box that moved in a zone whose master has gone.
        """
        for device_id, address in list(self._joined.items()):
            speaker = self._speakers.get(device_id)
            if speaker is None or speaker.ip == address:
                continue
            self.log("zone", f"{speaker.name} moved to {speaker.ip}; taking it back there")
            self._joined.pop(device_id)
            await master.slave_left(address)

    async def _zone(self) -> ZoneMasterPort:
        """The running master, started if the switch has just come on."""
        if self.master is not None:
            return self.master
        master = self.ports.open_zone_master(
            bind_ip=self.options.bind_ip,
            device_id=self.options.device_id,
            log=self.log,
            events=self.events,
            slave_heard=self._heard_from,
            # M2 REPLACES the select path. A forwarded preset press carries the ContentItem and no
            # number, so acting on it would switch the zone to the pressed preset on the FIRST
            # digit - which is the opposite of dialling, where an intermediate digit does nothing.
            # The number comes from the box's own notification channel instead.
            ignore_selects=True,
            # The run's one resolver, whose BMX registry completes a relative Orion channel url the
            # way a speaker completes it from its own - the same one every /select goes through.
            locations=self.locations,
        )
        # Held BEFORE it is started: start() binds five listeners one after another, so a failure
        # or a cancel in the middle would otherwise leave the bound ones with nothing holding them
        # and nothing able to close them.
        self.master = master
        try:
            await master.start()
        except BaseException:
            self.master = None
            await master.stop()
            raise
        return master

    async def _let_go(self, master: ZoneMasterPort, believed: frozenset[str]) -> None:
        """Drop the boxes that are no longer ours - sending nothing to a box that left by itself.

        A box on AUX is one somebody is listening to, and the document that would take it out of
        the zone is the one that puts it into standby. So it is sent nothing at all: it stops being
        a member, and nothing is sent to the boxes that stay either - a zone document costs a
        playing box about four seconds of silence, measured 2026-09-08 (``master.slave_left``).

        A box a PERSON took out of multiroom is the one exception, and it is asked by the flag
        rather than by the reason it left. That box is still our slave, and a slave plays nothing
        it is told to play by itself - it forwards it to us - so it is released on the wire first
        and handed its channel after (``master.release``, measured 2026-09-24).
        """
        for device_id in sorted(self._joined.keys() - believed):
            address = self._joined.pop(device_id)
            if device_id in self._out_of_multiroom:
                self.log("zone", f"{self._name(device_id)} is out of multiroom; releasing it")
                await master.release(address)
                await self._on_its_own(device_id, address)
                continue
            self.log("zone", f"{self._name(device_id)} is not ours any more; leaving it as it is")
            await master.slave_left(address)

    async def _on_its_own(self, device_id: str, address: str) -> None:
        """Hand a box a person switched out of multiroom the channel it was hearing.

        Only for a box a PERSON took out, and only once it has been released. A box that left by
        itself went to AUX or Bluetooth and somebody is listening to what it chose, so selecting a
        station on it is the one thing that must never happen.

        Taking a room out of the group should not stop the music in that room, and the box can
        fetch the channel with nothing else running: the url is the local service's own playback
        address, the same one that stands in the box's presets. The release has just put the box
        into STANDBY, and this ``/select`` wakes it (measured 2026-09-24, Questions 5 and 6: sent at
        once, it plays). From here it plays on its own, out of step with the house, which is what
        stepping out means.

        A library station is asked for audio once more, through the guard, right before the
        ``/select`` (user, 2026-12-13: checked every time, the hand-over included): it was heard
        when it was dialled or at the start, which may be hours ago. That asking takes up to
        ``library.no_audio_s``, so it runs in a task of its own, outside this pass and its lock
        (``_hand_over_once_heard``): a dial books its number under the lock, and a person pressing
        a number must not wait out the asking. A house channel needs no asking and is handed over
        here. Either way the box is handed the station the house is on, or nothing: no walk along
        the shelf.

        A failure is logged and left. The box is out of the zone either way, and the next thing the
        person presses is the retry.
        """
        channel = self._the_channel_to_play()
        if channel is None:
            self.log("zone", f"{self._name(device_id)} is out of multiroom; nothing is playing to leave it playing")
            return
        if reserved_for_the_library(channel.number):
            self._hand_over_soon(device_id, address, channel)
            return
        await self._hand_over(device_id, address, channel)

    def _hand_over_soon(self, device_id: str, address: str, channel: Channel) -> None:
        """Ask the library ``channel`` and hand it to the released box, without holding the pass for it.

        Kept with the channel starts, so a stop ends it the way it ends them, and anything it
        raises is said in one line.
        """
        task = asyncio.create_task(self._hand_over_once_heard(device_id, address, channel))
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(self._say_if_it_failed("handing a library station to a box out of multiroom"))

    async def _hand_over_once_heard(self, device_id: str, address: str, channel: Channel) -> None:
        """Hand the released box the library ``channel`` once it gave audio, if nothing changed meanwhile.

        The asking runs outside the lock; the hand-over takes it, and asks again what the asking
        may have changed: the box may be back in the zone or no longer out of multiroom, the switch
        may be off, and the house may be on another station. Any of those, and the box is handed
        nothing, in one line, because the station heard is no longer the one the box would leave.
        """
        said = f"{self._name(device_id)} is out of multiroom"
        # The box fetches the address itself, unguarded by us, so what this asking covers is the
        # address as it answers NOW; an answer that changes between here and the box's own fetch
        # (seconds) is the gap that remains.
        if not await self._still_gives_audio(channel, said=said):
            return
        async with self._lock:
            still_out = device_id in self._out_of_multiroom and device_id not in self._joined
            if not (still_out and self._on and self._the_channel_to_play() == channel):
                self.log("zone", f"{said}: the house moved on while {channel.name} was asked; handing it nothing")
                return
            await self._hand_over(device_id, address, channel)

    async def _hand_over(self, device_id: str, address: str, channel: Channel) -> None:
        """``/select`` ``channel`` on the released box, one line either way; a failure is the next press's retry."""
        try:
            await self._select_on_its_own(device_id, address, channel)
        except Exception as exc:  # noqa: BLE001 - the next press is the retry, so this must not raise
            self.log(
                "zone", f"{self._name(device_id)}: {channel.name} could not be started on it ({type(exc).__name__})"
            )
            return
        # The /select woke a box in standby, and a station that is not one of its presets may bring
        # no report of its own: counted for the page's reading, never for membership.
        self.policy.handed_a_station(device_id, at=time.time())
        self.log("zone", f"{self._name(device_id)} is on its own now, playing {channel.name}")

    async def _select_on_its_own(self, device_id: str, address: str, channel: Channel) -> None:
        """Every ``/select`` this service sends, marked so the box's answer is not read as a person.

        A box outside the zone answers one by naming the preset slot that holds the station and
        sending one touch, which is a pressed preset in every respect but the count of touches
        (measured 2026-09-24). Read as a press it dialled the same channel and sent this again,
        every 0.65 s for 50 s in the flat; and on a box the release has just put to sleep it reads
        as the box being switched ON, which is the way back into multiroom. So each call is owed
        one selection and one touch, claimed by ``_claimed_as_our_selection`` and
        ``_claimed_as_our_echo`` - owed from BEFORE the send, because the selection arrives before
        the call returns.

        The location sent is ``self.locations.for_a_speaker``: absolute when the registry has
        already named its base, and otherwise as the channel stores it, for the box to complete
        through its own registry. It never waits for the registry, so a slow one cannot hold the
        pass lock some callers are under, nor eat the echo's window; the only thing awaited here
        is the box's own answer to the ``/select``.
        """
        location = self.locations.for_a_speaker(_speaker_location_of(channel))
        touch, selection = self._owed.owe_touch(device_id), self._owed.owe_selection(device_id)
        try:
            await self.ports.select_station(address, url=location, name=channel.name)
        finally:
            touch.until = selection.until = time.time() + OWN_SELECT_TAIL_S

    def _claimed_as_our_selection(self, device_id: str, *, at: float) -> bool:
        """Whether a selection this box reported at ``at`` is the echo a ``/select`` of ours is owed."""
        return self._owed.claim_selection(device_id, at=at)

    async def _take_in(self, master: ZoneMasterPort, believed: frozenset[str]) -> None:
        """Take in every box that belongs and is not in yet, all of them at once.

        Nothing arrives while a number is still open, because the channel is not decided yet and
        there is nothing correct to start. Measured in the fifth live run 2026-09-08 (OPEN-WORK
        rank 31): a box that named its own source 0.19 s after the press became a member the
        ordinary way, and the pass that took it in started the REMEMBERED channel; the number
        completed 0.4 s later naming a different one, and every box was switched over. Two stations
        fetched for a press that named ONE channel, and each room already playing pays a stop and a
        re-buffer of 3.5 to 4 s for it (``master.slave_left``).

        The wait is bounded by the dialling window and by nothing else - at most
        :data:`soundtouch_zonemaster.domain.dialling.WINDOW_CEILING_S` - because a deadline is armed at the press and
        only a further press moves it. ``deadline`` covers steps as well as digits, and a step
        changes the channel exactly as a number does.
        """
        arriving = sorted(device for device in believed - self._joined.keys() if self._may_try(device))
        if self._dialler.deadline() is not None:
            self._note_the_wait(arriving)
            return
        self._note_the_wait([])
        if not arriving:
            return
        if not await self._play_the_channel(master):
            # A box joined to a zone that plays nothing is refused its stream; the pass asked for
            # once MPD is free takes it in.
            return
        # That wait lasts as long as somebody else's server takes to answer, up to ten seconds,
        # and the house can change its mind inside it. So the question is asked again before
        # anything is SENT: a box taken over after it went to AUX is dropped again on the next
        # pass without being told - which is right for a box that left by itself, and would leave
        # this one playing our stream for good with the input somebody just chose gone.
        still: frozenset[str] = self._who_belongs() if self._on else frozenset()
        for device_id in sorted(set(arriving) - still):
            self.log("zone", f"{self._name(device_id)} changed its mind while the station started")
        arriving = [device_id for device_id in arriving if device_id in still]
        if arriving:
            await asyncio.gather(*(self._take_one(master, device_id) for device_id in arriving))

    def _note_the_wait(self, waiting: list[str]) -> None:
        """Say which boxes wait for a number when that changes, and never in between.

        A pass runs for every frame a box sends, and while somebody dials that is several a
        second: measured 2026-09-20, eleven identical lines in 0.9 s, burying the lines about the
        channel change they were waiting for. An empty list ends the wait without a line.
        """
        now = frozenset(waiting)
        if now == self._last_reported.waiting_on_a_number:
            return
        self._last_reported.waiting_on_a_number = now
        if now:
            self.log("zone", f"{self._names(waiting)}: waiting, because a number is still being dialled")

    async def _put_back_what_the_zone_left_behind(self, master: ZoneMasterPort) -> None:
        """Move a box that is on a stream the zone has left onto the one it is playing.

        The safety net over rank 22: a box can end up driven on a channel a station change never
        reached, and it plays the old stream until that stream stops - then falls silent with the
        new station's name on its display, which is what a person in the room notices first.

        It runs HERE, in the pass, and that is the whole reason it is safe. The pass is the one
        place that talks to speakers and it is serialised, so this cannot race the switch it is
        repairing; the master's own switch lock is the second half of that. Doing it from the
        report path instead would fire on every report a box sends, needing a guard against
        re-setting a box already being moved, and doing it in the close handler would need an
        await inside a teardown that may itself be being cancelled.

        After ``_take_in``, because a box arriving in this same pass is joined to the right station
        by that and has nothing to be put back onto.
        """
        for address in master.slaves_left_on_an_old_stream():
            if await master.put_back_on_the_station(address):
                self.log("zone", f"{self._name_of(address)} was left on an old stream and was put back")

    def _may_try(self, device_id: str) -> bool:
        """Whether a box that refused earlier may be tried again yet (:data:`JOIN_RETRY_S`)."""
        refused = self._refused.get(device_id)
        return refused is None or time.monotonic() - refused >= JOIN_RETRY_S

    async def _take_one(self, master: ZoneMasterPort, device_id: str) -> None:
        """One box into the zone, without the room hearing what it was playing on its own.

        A box that has just been switched on plays its OWN last station while it waits to be taken
        in - measured 2026-09-08, 4.7 s of it, and the user heard it. So it is turned down to zero
        first, joined, and faded back up to the level it was on once it has let go of that station.

        Its failure is still its own and reaches nobody else, and the volume is put back on every
        path out of here: a box that refuses to join is turned up again at once, because it keeps
        playing its own station and a silent speaker is worse than the wrong one.
        """
        speaker = self._speakers[device_id]
        level = await self._turn_it_down(speaker)
        try:
            await master.add_slave(speaker.ip)
        except Exception as exc:  # noqa: BLE001 - a box that will not join is not the others' problem
            self._refused[device_id] = time.monotonic()
            # The retry is named here because it is the only place it can be seen. A pass that
            # skips a box inside its quiet period returns before every log line it has, so the
            # skip itself is silent - and a line per pass would be a line a second. One line, at
            # the moment it happens, saying what will happen next.
            self.log(
                "zone",
                f"{speaker.name} ({speaker.ip}) did not join: {type(exc).__name__}: {exc}"
                f"; not tried again for {JOIN_RETRY_S:.0f} s",
            )
            await self._turn_it_back_up(speaker, level, fade=False)
            return
        self._refused.pop(device_id, None)
        self._joined[device_id] = speaker.ip
        self.policy.taken_in(device_id)
        self.log("zone", f"{speaker.name} joined; {len(self._joined)} in the zone")
        await self._turn_it_back_up(speaker, level, fade=True)

    async def _play_the_channel(self, master: ZoneMasterPort) -> bool:
        """Start the stream of the channel the zone is on, if it is not already running.

        Lazily on purpose: a zone nobody is in must not pull a radio station all night.

        Called with the pass's lock held, so an MPD that stays in use is not waited for: nothing is
        started, another pass is asked for once MPD is free, and only then is the answer False.
        """
        if master.station is not None:
            return True
        channel = self._the_channel_to_play()
        if channel is None:
            if self._channel is None or not reserved_for_the_library(self._channel):
                self.log("channels", "no channel to play; nothing has been seeded and the list is empty")
            return True
        if await self._start_the_channel(master, channel, in_the_pass=True):
            return True
        self._ask_for_a_pass_once_mpd_is_free(channel)
        return False

    def _ask_for_a_pass_once_mpd_is_free(self, channel: Channel) -> None:
        """One task that waits for MPD off the pass's lock; every pass that gives up shares it."""
        if self._pass_owed is not None and not self._pass_owed.done():
            return

        async def wait() -> None:
            async with self._mpd_lock.taken():
                self._wanted.set()

        self.log("mpd", f"mpd is busy; channel {channel.number} waits until mpd is free")
        self._pass_owed = asyncio.create_task(wait(), name="a pass once mpd is free")
        self._starting.add(self._pass_owed)
        self._pass_owed.add_done_callback(self._starting.discard)

    def _start_the_channel_soon(self, master: ZoneMasterPort, channel: Channel) -> None:
        """Start a channel WITHOUT making the next gesture wait for it (OPEN-WORK rank 172).

        ``master.play`` waits up to ten seconds for somebody else's server, and it is written so
        that several presses may be inside it at once: it bumps a generation, takes its own lock
        AFTER that wait, and a call that finds a newer one gives up and stops the source it made.
        Its docstring says it outright - "no press is made to wait ten seconds on another". Awaiting
        it from the dialling loop puts exactly that wait back in front of every other deadline the
        loop holds, which is what made a key held in the flat on 2026-09-20 act 4.67 s late.

        The task is kept in a set while it runs, because asyncio holds only a weak reference to a
        task and one nobody else holds can be collected mid-flight. Anything it raises is said in
        one line here rather than left to the loop's default handler, which reports it at whatever
        unrelated moment it happens to notice.

        It begins at once rather than at the loop's next turn, so its token is taken and its place
        in line for MPD is ahead of whoever asks after the booking. A step already waiting for the
        pass's lock is woken before a task created now would run, and would find MPD free and still
        holding the channel being left.
        """
        task = asyncio.create_task(self._start_the_channel(master, channel), eager_start=True)
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(self._say_if_starting_a_channel_failed)

    def _say_if_starting_a_channel_failed(self, task: asyncio.Task[object]) -> None:
        """One line for a channel start that raised. A cancel is how a stop ends it, not news."""
        self._say_if_it_failed("starting a channel")(task)

    def _say_if_it_failed(self, what: str) -> Callable[[asyncio.Task[object]], None]:
        """The done-callback of a background task: one line naming ``what`` it was doing when it raised.

        Kept apart per task so a failure reads as what failed: a re-asking or a hand-over that
        raised is no channel start, and a line saying so would send the reader to the wrong code.
        """

        def say(task: asyncio.Task[object]) -> None:
            if task.cancelled():
                return
            failure = task.exception()
            if failure is not None:
                self.log(ERROR_KIND, f"{what}: {type(failure).__name__}: {failure}")

        return say

    async def _stop_starting_channels(self) -> None:
        """End any channel start still in flight, so a stop does not wait out a dead station."""
        starting = tuple(self._starting)
        for task in starting:
            task.cancel()
        await asyncio.gather(*starting, return_exceptions=True)

    async def _start_the_channel(self, master: ZoneMasterPort, channel: Channel, *, in_the_pass: bool = False) -> bool:
        """Put one channel on the zone: whatever produces its sound first, then the stream itself.

        The ONE place a channel is started, and that is a rule rather than a tidy-up. A channel
        reaches the zone two ways - the pass starts one when it takes a box in, and a dialled
        number starts one from its own line - so a kind that needs something done first, as an MPD
        channel does, would otherwise have to be remembered in both. Forgetting one of them is
        silent: the feature works when a box is switched on and not when somebody presses the
        number, which is the half a person uses. Here, a third caller cannot forget what it does
        not have to remember.

        **Only the latest start may finish.** Starts run concurrently (a dialled one is a task of
        its own), and this one awaits MPD before ``play`` takes its generation, so without an order
        a second number dialled while MPD answered the first could reach ``play`` first and the
        EARLIER press would win the zone while ``_channel`` named the later one. So each start takes
        a token before its first suspension, holds ``_mpd_lock`` across the MPD half, and gives up
        on finding a later token - on entering the lock (it never touches MPD) or after MPD has
        answered (the later start loads MPD after it). A radio channel goes through the same token,
        because it overtakes an MPD channel and is overtaken by one alike.

        False only for a start made ``in_the_pass``, whose caller holds the pass's lock, that found
        MPD in use for too long (``MpdLock.taken_soon``) and did nothing. It takes its token only
        once it holds MPD, so that giving up overtakes no start still loading: no number is booked
        while the pass runs, so that one is for the same channel.
        """
        mine = None if in_the_pass else self._a_start_s_token(channel)
        try:
            async with self._mpd_lock.taken_soon() if in_the_pass else self._mpd_lock.taken() as held:
                if held is False:
                    return False
                if mine is None:
                    mine = self._a_start_s_token(channel)
                if mine != self._starts_asked:
                    return True
                await self._remember_where_mpd_is()
                # Asked again before the load: a start overtaken while MPD said where it was must not
                # load a channel the later start replaces, costing the book's place a rewind.
                if mine != self._starts_asked:
                    return True
                if channel.kind is ChannelKind.MPD:
                    await self._put_mpd_on(channel)
                if mine != self._starts_asked:
                    return True
            # From the lock's release to play() taking its generation nothing may suspend: releasing
            # it does not, and the item every slave is shown takes the speaker's form, which never
            # waits (the fetch completes the channel's own url itself, waiting for the registry). A
            # start let into the lock by this release therefore reaches play() after this one does,
            # and its later generation wins there as its later token won here.
            await self._play_on(master, channel)
            return True
        finally:
            if mine == self._starts_asked:
                self._headed_for = None

    async def _play_on(self, master: ZoneMasterPort, channel: Channel) -> None:
        """Point the zone at the stream of ``channel``: the last half of its start."""
        location = self.locations.for_a_speaker(_speaker_location_of(channel))
        station = await master.play(
            StationRequest(
                playback_url=channel.url,
                name=channel.name,
                content_item_xml=zonexml.station_content_item(url=location, name=channel.name),
                # A library station is somebody else's server: fetched only from public addresses.
                public_only=reserved_for_the_library(channel.number),
            )
        )
        if station is not None:
            # Only the call that WON writes it, which is why the answer is read rather than
            # discarded. Two starts can be inside ``play`` at once and the slow one routinely
            # finishes last; it comes back None, and a line that wrote the number regardless would
            # leave the house recorded as being on the channel that lost.
            self._on_air = channel.number

    def _a_start_s_token(self, channel: Channel) -> int:
        """The count a start of ``channel`` keeps, which overtakes every start before it."""
        self._starts_asked += 1
        self._headed_for = channel.number
        return self._starts_asked

    def _channel_of_the_zone(self) -> str | None:
        """The number of the channel the zone is on, or will be on once the start under way is done.

        The latest start wins, so while one runs the zone is as good as on its channel. Read from
        what plays alone, the number still playing would count as no change while another loads, and
        the house would end on that other one.
        """
        return self._headed_for if self._headed_for is not None else self._on_air

    def _the_mpd_connection(self) -> MpdControlPort:
        """The one control connection, opened the first time anything here needs it.

        Every caller comes through this, and that is a rule rather than a tidy-up. A connection
        thrown away after a failure and a connection never opened are the same ``None``, so a
        caller that reads the field for itself has to guess which of the two it is looking at.
        On 2026-09-20 in the flat one of them guessed wrong: after MPD closed an idle connection,
        every file step answered "nothing has reached mpd yet" and did nothing, for a channel MPD
        was holding at the time, until somebody dialled a channel and the other path reopened.

        Whether MPD has been GIVEN a channel is a different question with its own field,
        :attr:`_mpd_channel`, and that is the one a caller should be asking.

        Still lazy: a house with nothing but radio channels calls this never and opens nothing.
        """
        if self._mpd is None:
            self._mpd = self.ports.open_mpd(self.options.mpd_host, self.options.mpd_port, self.log)
        return self._mpd

    async def _put_mpd_on(self, channel: Channel) -> None:
        """Ask MPD for this channel's playlist BEFORE the master is pointed at the stream.

        The order is measured rather than tidy: MPD's ``httpd`` port does not listen at all until
        its output first opens, so a master pointed at the stream first is refused and backs off -
        the wait doubling to 30 s - and the flat is silent for as long as that lasts.

        **Nothing here raises.** A playlist MPD does not have is somebody's typo in the channel
        file, and a daemon that will not answer is a machine that needs attention; neither is worth
        the zone, which is holding every other room on every other channel. So it is said by name,
        once, and the stream is started anyway: that channel is silent with its name on the
        display, and the radio channels keep working. A connection that failed is thrown away
        rather than kept, because it would go on failing and every later channel change would
        report a fault that was over.
        """
        try:
            async with asyncio.timeout(MPD_TIMEOUT_S):
                await self._load(self._the_mpd_connection(), channel)
        except NotInMpdError:
            self.log("mpd", f"channel {channel.number} names {_what_it_plays(channel)}, which mpd does not have")
        except (MpdError, OSError) as exc:
            await self._mpd_would_not(f"channel {channel.number}", exc)
        else:
            # Only once MPD has taken it: this is what the position is written against later, and
            # a channel recorded here that MPD never loaded would put one book's place on another.
            self._mpd_channel = channel.number

    async def _load(self, mpd: MpdControlPort, channel: Channel) -> None:
        """A stored playlist is one ``load``; a directory is listed, put in OUR order, and queued.

        The directory's order is the domain's (OPEN-WORK rank 11, decision C), which is why the
        files are listed and added one by one instead of MPD being handed the directory. Its place
        is found by the file's NAME in the files as they are now, because a file added since the
        house left would otherwise move the index onto another chapter.
        """
        if not channel.mpd_directory:
            await mpd.play_entry(channel.mpd_entry, place=self._where_to_come_back_to(channel.number), end=channel.end)
            return
        listed = await mpd.files_under(channel.mpd_directory)
        # No videos: MPD lists one beside its album for its sound track.
        files = play_order(without_videos(listed))
        if not files:
            holds = f"only video files ({len(listed)}), which are not played" if listed else "no files mpd can play"
            self.log("mpd", f"channel {channel.number}: {_what_it_plays(channel)} holds {holds}")
        elif left_out := len(listed) - len(files):
            holds = f"video files ({left_out}), which are left out"
            self.log("mpd", f"channel {channel.number}: {_what_it_plays(channel)} holds {holds}")
        place = self._where_to_come_back_to(channel.number, files=files)
        await mpd.play_files(files, place=place, end=channel.end)

    def _where_to_come_back_to(self, number: str, *, files: Sequence[str] | None = None) -> Place | None:
        """The remembered place, stepped back by the overlap, or nothing for a channel never left.

        With ``files``, the place is first found in them by name (``Place.found_in``): a directory
        channel's files can have changed since, a stored playlist's are not read to save a round
        trip, and its index is what it has always been trusted by.

        The overlap is applied HERE and not where the place is written down, so that what is
        recorded stays where the house actually stopped: the setting can then be changed, or set
        to zero, without anything already written meaning something else.
        """
        place = self._positions.get(number)
        if place is not None and files is not None:
            place = place.found_in(files)
        return place.resumed(rewind_s=self._preferences.rewind_s) if place is not None else None

    async def _step_inside_the_channel(
        self, channel: Channel, steps: int, *, by_directory: bool = False, only_to_another: bool = False
    ) -> PlayOutcome:
        """Move by whole files INSIDE an MPD channel, which is what next and previous mean there; say how it went.

        Called with the pass's lock held, and talks to MPD under ``_mpd_lock`` like every other
        exchange: the one connection this service keeps cannot carry two coroutines' commands at
        once, and a channel start or the idle watch does not hold the pass's lock. An MPD that stays
        in use is waited for only ``MPD_LOCK_WAIT_S``, because the switch-off and every box joining
        wait behind the pass's lock: the step is then not carried out, and one line says so.

        The entry is worked out here and NAMED (``play N``), never left to MPD's ``next`` and
        ``previous``: those stop at the end of the queue when ``repeat`` is off, and a press past
        either end wraps on every channel (user, 2026-09-24) - a ``stop`` channel included, because
        its ``stop`` is for the natural end, when nobody is there. Three taps are one jump of three,
        so it is one ``status`` and one ``play`` under one bound, whatever the count.

        A step is not a channel change, so nothing is started here and the stream is not touched -
        the same httpd URL carries whatever MPD plays next, and no room pays the silence a station
        change costs. Nothing raises, for the reason :meth:`_put_mpd_on` says.

        ``by_directory`` is a HELD key (OPEN-WORK rank 11, decisions D, G, H): the first file of the
        next directory, or of this one when previous is held from inside it. It reads the queue's
        paths, so it works on a stored playlist the same as on a directory channel.

        ``only_to_another`` is the web page: a channel with one entry wraps onto the entry playing,
        and the page says there is nothing to step to where a key starts that entry over.
        """
        async with self._mpd_lock.taken_soon() as held:
            if held:
                return await self._step_in_mpd(
                    channel, steps, by_directory=by_directory, only_to_another=only_to_another
                )
        self.log("mpd", f"channel {channel.number}: mpd is busy, so the step is not carried out")
        return PlayOutcome.NOT_READY

    async def _step_in_mpd(
        self, channel: Channel, steps: int, *, by_directory: bool, only_to_another: bool
    ) -> PlayOutcome:
        """The exchange of :meth:`_step_inside_the_channel`, with ``_mpd_lock`` held."""
        if self._mpd_channel is None:
            self.log("mpd", f"channel {channel.number}: nothing has reached mpd yet, so there is no file to step")
            return PlayOutcome.NOT_READY
        if self._mpd_channel != channel.number:
            # The channel stepped was booked and never loaded, or another was booked since the key:
            # a file stepped now would be one in a book nobody named, and lose its place.
            held = f"mpd holds channel {self._mpd_channel}"
            self.log("mpd", f"channel {channel.number}: {held}, so the step is not carried out")
            return PlayOutcome.NOT_READY
        try:
            async with asyncio.timeout(MPD_TIMEOUT_S):
                mpd = self._the_mpd_connection()
                status = await mpd.status()
                if by_directory:
                    target = directory_jump(await mpd.queue_files(), current=status.song, steps=steps)
                else:
                    target = entry_after(current=status.song, length=status.playlist_length, steps=steps)
                if target is None:
                    self.log("mpd", f"channel {channel.number}: mpd holds no queue, so there is no file to step to")
                    return PlayOutcome.NOT_READY
                if only_to_another and target == status.song:
                    return PlayOutcome.NOWHERE
                await mpd.play_at(target)
        except (MpdError, OSError) as exc:
            await self._mpd_would_not(f"channel {channel.number}", exc)
            return PlayOutcome.NOT_READY
        return PlayOutcome.STEPPED

    async def _remember_where_mpd_is(self, *, save_within_s: float | None = None) -> None:
        """Write down how far into its channel MPD has got, before the house leaves it.

        Called wherever a channel is about to be replaced and on the way out, and it is idempotent:
        it takes the channel MPD was holding and leaves none behind, so a second call with nothing
        in between writes nothing. That is what lets the stand-down call it on every pass with the
        switch off without a file write each time. ``save_within_s`` bounds how long the save is
        waited for (``TimeoutError`` past it, the write still queued); the stand-down passes one.

        **An absent ``elapsed`` is not a position of zero, and an absent ``song`` is not the first
        track.** A stopped MPD carries neither key at all (measured 2026-09-10), and recording
        either as zero would put the start of the book over a real place in it with nothing to
        report - the channel would simply begin again next time, which is the one failure this
        feature can cause. So a status missing either half writes nothing: half a place is not a
        place, and the one that is already written down is better than half a new one.

        **The one exception is a ``stop`` channel that ran out** (user, 2026-09-24): stopped with
        its queue still loaded, which a real MPD 0.24.6 was measured to leave at the natural end.
        The place written down before that is somewhere near the end, and coming back to it would
        play a few seconds and fall silent again, so it is forgotten and the book starts over. A
        ``wrap`` channel never runs out, so the same status there is something else and a real
        place is kept.
        """
        number, self._mpd_channel = self._mpd_channel, None
        if number is None:
            return
        await self._write_down_the_place(number, save_within_s=save_within_s)

    async def _write_down_the_place(self, number: str, *, save_within_s: float | None = None) -> None:
        """How far MPD has got in channel ``number``, written down; MPD keeps holding the channel.

        The half of :meth:`_remember_where_mpd_is` a pause needs as well, which goes on holding the
        channel in MPD.
        """
        try:
            async with asyncio.timeout(MPD_TIMEOUT_S):
                status = await self._the_mpd_connection().status()
        except (MpdError, OSError) as exc:
            await self._mpd_would_not(f"channel {number}", exc)
            return
        if status.ran_out() and self._stops_at_its_end(number):
            await self._forget_where_it_was(number, within_s=save_within_s)
            return
        if status.elapsed is None or status.song is None:
            return
        file = await self._the_file_at(number, status.song)
        self._positions[number] = Place(track=status.song, seconds=status.elapsed, file=file)
        await self._save_the_state(within_s=save_within_s)

    async def _the_file_at(self, number: str, track: int) -> str | None:
        """The path of that queue entry, for a directory channel, whose order can change under it.

        Nothing for a stored playlist, whose place is trusted by its index and costs no extra
        exchange; and nothing when MPD will not say, because a place with its index is still better
        than none - it is written down anyway rather than lost with the name.
        """
        channel = self._channels.by_number(number)
        if channel is None or not channel.mpd_directory:
            return None
        try:
            async with asyncio.timeout(MPD_TIMEOUT_S):
                queue = await self._the_mpd_connection().queue_files()
        except (MpdError, OSError) as exc:
            await self._mpd_would_not(f"channel {number}", exc)
            return None
        return queue[track] if 0 <= track < len(queue) else None

    def _stops_at_its_end(self, number: str) -> bool:
        """Whether that channel falls silent at its natural end rather than starting again."""
        channel = self._channels.by_number(number)
        return channel is not None and channel.end is ChannelEnd.STOP

    async def _forget_where_it_was(self, number: str, *, within_s: float | None = None) -> None:
        """Drop a channel's place, so it starts from the beginning the next time it is dialled."""
        if self._positions.pop(number, None) is None:
            return
        self.log("mpd", f"channel {number} ran out, so it starts from the beginning next time")
        await self._save_the_state(within_s=within_s)

    async def _mpd_would_not(self, what: str, exc: Exception) -> None:
        """Say what MPD did not do, and throw the connection away so the next attempt is fresh.

        One place, because everything this service asks of MPD fails the same way and for the same
        reasons, and a policy written twice is a policy that will be changed once. TimeoutError is
        an OSError, so the bound on each call arrives here with everything else.
        """
        where = f"{self.options.mpd_host}:{self.options.mpd_port}"
        self.log("mpd", f"{what}: mpd at {where} did not take it ({type(exc).__name__}: {exc})")
        await self._forget_the_mpd_connection()

    async def _forget_the_mpd_connection(self) -> None:
        """Close the connection and forget it, so the next channel change opens a fresh one.

        Called after a failure and by the stand-down, which runs on every pass with the switch off
        and so usually finds nothing open. Closing can fail on a socket that is already gone, and
        both callers are on a path that must finish - so a raise would replace a channel nobody can
        hear, or a zone that has to be let go, with a service nobody can use.
        """
        mpd, self._mpd = self._mpd, None
        if mpd is None:
            return
        with contextlib.suppress(Exception):
            await mpd.close()

    async def _stand_down(self) -> None:
        """Let the house alone: dissolve the zone, stop the stream, and give up the ports.

        Idempotent, and the same thing whether the switch went off or the service is ending. From
        a speaker's side those are one event: the zone is over, and it is on its own again.

        Remembering where MPD was is best-effort: a store that cannot be written (SQLite busy, a
        PostgreSQL statement timeout) must not stop the zone from being let go, because the
        speakers would otherwise stay bound to a master that has already given up. A failed write
        is logged and the dissolve goes on exactly as it would have. So is one that does not come
        back within ``STAND_DOWN_SAVE_S``: a database host that vanished holds a call for minutes
        where nothing reaches it, and the dissolve waits for nothing it cannot bound. The write
        itself stays queued, and the close still waits for it within its own bound.
        """
        # A house stood down is not paused: the noted levels go back at the next pass, as after any
        # join the stand-down cut short, and a channel MPD paused is loaded afresh when it next starts.
        self._paused_at = None
        self._quiet_since = None
        self._mpd_paused = None
        if self.master is not None or self._standing_down is not None:
            # A start still in its MPD half was handed the master this stand-down stops: it gives
            # up at its next token check rather than play() on it and fetch for nobody.
            self._starts_asked += 1
            self._headed_for = None
        await self._let_mpd_go()
        await self._stop_fading()
        await self._stop_house_writes()
        master, self.master = self.master, None
        self.policy.zone_dissolved(self._joined)
        for device_id in self._joined:
            # The dissolve puts it in standby, so its sleeping says nothing about its power key.
            self._stop_watching_it_come_on(device_id)
        self._joined.clear()
        if master is not None:
            self._standing_down = master
        going = self._standing_down
        if going is None:
            return
        self.log("zone", "standing down: dissolving the zone")
        # Released only once it is down: a stop that interrupts either await leaves it here for the
        # next stand-down, which dissolves the boxes not yet told and closes the listeners.
        await going.dissolve()
        await going.stop()
        self._standing_down = None

    async def _let_mpd_go(self) -> None:
        """Write down where MPD had got to and close its connection, under ``_mpd_lock``.

        The lock is waited for at most ``MPD_TIMEOUT_S``: a start in its MPD half gives up at its
        next token check, and one exchange of it is bounded by that much. Not got within it, MPD
        is left as it is - asking it, or closing the connection, under a start still reading it
        would break that start - and the next stand-down (every pass with the switch off) tries
        again. On the way out the starts are cancelled first, so the lock is free there.
        """
        async with self._mpd_lock.taken_within(MPD_TIMEOUT_S) as held:
            if held:
                await self._remember_where_mpd_is_for_the_stand_down()
                # Right after the last thing that asks MPD anything. Left open, the connection outlives
                # the service holding it until a garbage collection reaches it, and through an evening
                # with the switch off it is a socket MPD drops after its own idle timeout anyway.
                await self._forget_the_mpd_connection()
                return
        self.log("mpd", f"mpd is still busy after {MPD_TIMEOUT_S:g} s; the house is switched off without it")

    async def _remember_where_mpd_is_for_the_stand_down(self) -> None:
        """Best-effort: a store that cannot be written must not keep the zone from being let go."""
        try:
            await self._remember_where_mpd_is(save_within_s=STAND_DOWN_SAVE_S)
        except StoreError as exc:
            self.log(ERROR_KIND, f"could not remember where mpd was, so the house dissolves without it: {exc}")
        except TimeoutError:
            self.log(
                ERROR_KIND,
                f"could not remember where mpd was within {STAND_DOWN_SAVE_S:g} s, so the house dissolves "
                "without waiting for it; the write stays queued",
            )

    def _power_for_the_page(self, device_id: str) -> SpeakerPower:
        """What the page shows and decides on: the box's last word, or the house's press it has not answered yet.

        POWER toggles, so a press must be counted before the box reports it: a box woken onto a
        selection that is not one of its presets names no source of its own at all, and a second
        press read from the old STANDBY would switch it straight back off.
        """
        power = power_of(self.policy.last_source(device_id))
        if power is SpeakerPower.STANDBY and self.policy.is_waking(device_id):
            return SpeakerPower.ON
        if power is SpeakerPower.ON and self.policy.is_going_off(device_id):
            return SpeakerPower.STANDBY
        return power

    def _ask_the_levels_nobody_reported(self) -> None:
        """Ask each box that is on, and whose level the house has never heard, for its volume.

        A box reports its level only when it changes, so one that was playing before the service
        started - or one the house never wrote to - has none, and the page draws its slider with
        no knob. Only read, never written, so nothing is heard. The console nobody allowed is never
        asked, and a box being faded in is the fade's: its level is the note in ``_muted``. A box
        whose channel is down is not asked either, for the rule ``HouseVolume.wrote`` follows: its
        level would go stale unheard. Its channel opening asks for a pass, which asks it then.
        """
        now = time.monotonic()
        for device_id, speaker in self._speakers.items():
            if self._lacks_a_level(speaker, now=now):
                self._level_asked_at[device_id] = now
                self._level_reads[device_id] = asyncio.create_task(self._ask_its_level(speaker))

    def _lacks_a_level(self, speaker: Speaker, *, now: float) -> bool:
        """Whether this box is on, its level unknown, and no question for it out or just answered with nothing."""
        device_id = speaker.device_id
        if device_id in self._level_reads or device_id in self._muted or self._is_protected(speaker):
            return False
        if self._house_volume.level_of(device_id) is not None or not self._house_volume.can_be_heard(device_id):
            return False
        asked_at = self._level_asked_at.get(device_id)
        if asked_at is not None and now < asked_at + LEVEL_ASK_AGAIN_S:
            return False
        return self._power_for_the_page(device_id) is SpeakerPower.ON

    async def _ask_its_level(self, speaker: Speaker) -> None:
        """One box's volume, written down unless something newer was heard while the question was out."""
        try:
            async with asyncio.timeout(LEVEL_READ_BOUND_S):
                level = await self.ports.read_volume(speaker.ip)
        except Exception as exc:  # noqa: BLE001 - asked again after LEVEL_ASK_AGAIN_S; nothing waits on it
            self.log("volume", f"{speaker.name}: its volume did not come ({type(exc).__name__}); asked again later")
            return
        finally:
            self._level_reads.pop(speaker.device_id, None)
        if level >= 0 and self._house_volume.answered(speaker.device_id, level):
            self.log("volume", f"{speaker.name}: at {level}, asked")

    async def _stop_asking_the_levels(self) -> None:
        """End every question for a volume still out; an unanswered one is simply not written down."""
        reads = list(self._level_reads.values())
        for task in reads:
            task.cancel()
        await asyncio.gather(*reads, return_exceptions=True)

    def _power_known(self, speaker: Speaker) -> SpeakerPower:
        """On or in standby; a box that has named no source yet is refused, as the page cannot tell which."""
        power = self._power_for_the_page(speaker.device_id)
        if power is SpeakerPower.UNKNOWN:
            raise SpeakerRefusedError(SpeakerRefusal.UNKNOWN, speaker.device_id)
        return power

    def _page_lock(self, device_id: str) -> asyncio.Lock:
        """The lock one box's page requests take in turn, so two never decide from the same reading."""
        return self._page_box_locks.setdefault(device_id, asyncio.Lock())

    async def _switch_one(self, speaker: Speaker, *, on: bool, asked_by: str) -> bool:
        """Switch one box on or off for the web page; whether anything changed."""
        async with self._page_lock(speaker.device_id):
            await self._what_it_plays_now(speaker)
            power = self._power_known(speaker)
            changed = await (self._switch_on(speaker, power, asked_by) if on else self._switch_off(speaker, power))
        word = "on" if on else "off"
        self.log(
            "page", f"page: {asked_by} switched {speaker.name} {word}" + ("" if changed else f": it was {word} already")
        )
        return changed

    async def _switch_on(self, speaker: Speaker, power: SpeakerPower, asked_by: str) -> bool:
        """A box in standby is woken by its own POWER key and joins multiroom, the house on with it.

        It is woken the way a person's press wakes it, and noted as woken at once: the box names its
        own station a moment later, and the pass takes it in on either. A box that is out of
        multiroom comes back in, as one switched on by hand does. A box already on is left as it is.
        """
        if power is SpeakerPower.ON:
            return False
        await self._into_multiroom(speaker, power, asked_by)
        return True

    async def _into_multiroom(self, speaker: Speaker, power: SpeakerPower, asked_by: str) -> None:
        """Bring one box into the house's zone: back in if it was out, woken if it sleeps, the house on.

        The key is pressed before anything else changes: a box that does not answer costs the
        request, never the house's switch or the box's flag.
        """
        device_id = speaker.device_id
        if power is SpeakerPower.STANDBY:
            # Watched from before the press: the box may say that it came on before the press returns.
            self._watch_it_come_on(speaker, asked_by)
            try:
                await self.ports.press_key(speaker.ip, BoxKey.POWER)
            except BaseException:
                self._stop_watching_it_come_on(device_id)
                raise
        # Noted as woken whether it slept or played on its own: a box playing its own stream does
        # not belong by its source, and the wake is what the next pass takes it in on.
        self.policy.woke(device_id, at=time.time())
        if device_id in self._out_of_multiroom:
            self._out_of_multiroom.discard(device_id)
            self._queue_the_state()
        if not await self.switch.is_on():
            await self.store.set_switch(on=True)
            self.log("switch", "the page switched the house on, for a speaker it switched on")
        self._wanted.set()

    async def _put_in_mode(self, speaker: Speaker, *, mode: SpeakerMode, asked_by: str) -> bool:
        """In multiroom or on its own, for the web page; whether anything changed."""
        async with self._page_lock(speaker.device_id):
            await self._what_it_plays_now(speaker)
            power = self._power_known(speaker)
            if mode is SpeakerMode.MULTIROOM:
                # A joined box flagged out is still in the zone only until the next pass lets it go:
                # "on its own" flags it and leaves the release to the pass. Clearing the flag before
                # then keeps it in, so the last press wins.
                changed = speaker.device_id not in self._joined or speaker.device_id in self._out_of_multiroom
                if changed:
                    await self._into_multiroom(speaker, power, asked_by)
            else:
                changed = await self._on_its_own_for_the_page(speaker, power)
        where = "in multiroom" if mode is SpeakerMode.MULTIROOM else "on its own"
        already = "" if changed else ": it was already"
        self.log("page", f"page: {asked_by} put {speaker.name} {where}{already}")
        return changed

    async def _on_its_own_for_the_page(self, speaker: Speaker, power: SpeakerPower) -> bool:
        """Out of multiroom, playing the house's channel alone.

        A box in the zone is let go by the next pass, which releases it and hands it the channel, as
        a double-tapped thumbs down does. Any other box is handed the channel now: the ``/select``
        wakes one in standby. A box already out and on is left as it is.
        """
        device_id = speaker.device_id
        if device_id in self._out_of_multiroom and power is SpeakerPower.ON:
            return False
        self._out_of_multiroom.add(device_id)
        self._queue_the_state()
        if device_id in self._joined:
            self._wanted.set()
        else:
            async with self._lock:
                await self._on_its_own(device_id, speaker.ip)
        return True

    async def _switch_off(self, speaker: Speaker, power: SpeakerPower) -> bool:
        """A box in the zone is released, which puts it in standby; any other box that is on gets its POWER key.

        The release is what the zone already sends a box it lets go, and the box answers it by going
        to standby. It is held out from here, or the next pass would take it straight back in.
        """
        if power is SpeakerPower.STANDBY:
            return False
        if await self._release_from_the_zone(speaker, said="was switched off from the page"):
            return True
        await self.ports.press_key(speaker.ip, BoxKey.POWER)
        self._stop_watching_it_come_on(speaker.device_id)
        self.policy.pressed_off(speaker.device_id, at=time.time())
        return True

    async def _release_from_the_zone(self, speaker: Speaker, *, said: str) -> bool:
        """Release one box from the zone, which puts it in standby; False when it is not in the zone.

        Under the pass's lock, so the pass cannot take it in again halfway; held out from here, or
        the next pass would take it straight back in. ``said`` is why, as the log line names it.
        """
        async with self._lock:
            address = self._joined.pop(speaker.device_id, None)
            master = self.master
            if address is None or master is None:
                return False
            self.policy.switched_off(speaker.device_id)
            self._stop_watching_it_come_on(speaker.device_id)
            await master.release(address)
        self.log("zone", f"{speaker.name} {said}; released it")
        return True

    def _watch_it_come_on(self, speaker: Speaker, asked_by: str) -> None:
        """Say once if a box the page switched on is still in standby ``POWER_ON_CHECK_S`` later."""

        async def check() -> None:
            await asyncio.sleep(POWER_ON_CHECK_S)
            if self.policy.is_asleep(speaker.device_id):
                self.log("page", f"page: {speaker.name} did not come on after {asked_by} switched it on")

        self._stop_watching_it_come_on(speaker.device_id)
        task = asyncio.create_task(check(), name=f"power on {speaker.device_id}")
        self._starting.add(task)
        self._power_on_watches[speaker.device_id] = task
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(lambda done: self._forget_the_watch(speaker.device_id, done))

    def _stop_watching_it_come_on(self, device_id: str) -> None:
        """End a box's on-check: it came on, or the house switched it off again and it sleeps for that reason."""
        watch = self._power_on_watches.pop(device_id, None)
        if watch is not None:
            watch.cancel()

    def _forget_the_watch(self, device_id: str, done: asyncio.Task[None]) -> None:
        """Drop a finished check, unless a newer one for the same box has taken its place."""
        if self._power_on_watches.get(device_id) is done:
            del self._power_on_watches[device_id]


def _what_it_plays(channel: Channel) -> str:
    """The playlist or the directory an MPD channel names, the way a log line says it."""
    if channel.mpd_directory:
        return f"directory {channel.mpd_directory!r}"
    return f"playlist {channel.mpd_entry!r}"


def _speaker_location_of(channel: Channel) -> str:
    """The location a speaker is handed for ``channel``: a station document, never its stream.

    Where the url came from decides whether it may already be a document: a library station and the
    house's MPD stream are streams whatever their shape, and only a house radio channel (one seeded
    from a box's preset, say) may carry a station document of its own.
    """
    stream_only = channel.kind is not ChannelKind.RADIO or reserved_for_the_library(channel.number)
    return speaker_location(channel.url, name=channel.name, stream_only=stream_only)
