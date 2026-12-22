"""The page's Stop, which pauses the house rather than switching it off, and the end of a pause.

Eighth in the chain, above the preferences and below the dialling. Above, because the end of a
pause goes back into an MPD channel by the rewind the preferences hold; below the dialling, because
a dialled number, a step, a play of the page, a box switched on and a box turned by hand are what
end a pause.

A pause takes every box in the zone to zero and notes the level it was on, the same note a join
keeps, so that everything that already guarantees a noted level comes back - a restart, a later
pass after the pause - covers a pause too. While paused, nothing puts the note of a box in the zone
back by itself: the pass leaves those notes alone, a fade in flight stops at zero, and a box the
page joins meanwhile joins at zero. A box that leaves the zone is given its own level back by the
next pass. MPD is paused as well, after its place is written down, so an audiobook picks up where
the house stopped and not where a muted stream had run on to.

Somebody switching a box on, or turning up one the pause made quiet, wants to hear it, and the house
has one stream for every room: either ends the pause for the whole house (user, 2026-12-21). The
press that ends it only brings the levels back, every box at its own, and is no step, also after a
tapped thumb. What follows, of the same hold or a new press, counts as it always does. What the
service does by itself ends nothing: a join it tries again, the station it hands a box out of
multiroom, and the reports of its own mutes.

Volume down at a box standing at zero ends nothing: what a box says of it has not been measured, and
a zero is what our own mute reports.

The page's power button is here too: every box in the zone to standby, the way the page switches
one off, which also ends a pause. So is the idle watch, which does the same once the house has been
paused, or an own channel has stood at its end, for ``membership.idle_off_min``.

The house's switch is never written here: the switch is the operator's (the ``switch`` command),
and the page only pauses or switches its speakers off.
"""

import asyncio
import time
from functools import partial
from typing import TYPE_CHECKING

from ...domain.housevolume import stepped
from ...domain.logfn import ERROR_KIND
from ..errors import MpdError, StoreError
from .preferences import PreferenceBook
from .zone import MPD_TIMEOUT_S

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ...domain.speakers import Speaker

__all__ = ["IDLE_LOOK_FLOOR_S", "IDLE_LOOK_S", "HousePause"]

IDLE_LOOK_S = 30.0
"""How often the idle watch looks, at most; a quarter of the idle time when that is shorter.

A minute or so late on half an hour costs nothing, and MPD is asked its state only this often."""

IDLE_LOOK_FLOOR_S = 1.0
"""How often the idle watch looks, at least: never more than once a second, whatever the idle time.

The preference already refuses anything between 0 and a minute; this holds the watch to that even
for an idle time that reached it some other way, since it shares its loop with the zone's clock."""


class HousePause(PreferenceBook):
    """Pausing the house from the page, and ending the pause."""

    async def _pause_the_house(self) -> bool:
        """Mute every box in the zone and pause MPD; whether the house was playing to anybody.

        Under the pass's lock, so no box is taken in or let go halfway through. The fades in flight
        are ended first: each one sees the pause and leaves its box at zero with its level noted.
        """
        async with self._lock:
            if self._paused_at is not None or not self._joined:
                return False
            self._paused_at = time.monotonic()
            self._turned.clear()
            await self._stop_house_writes()
            await self._stop_fading()
            members = [self._speakers[device_id] for device_id in self._joined if device_id in self._speakers]
            noted = [speaker for speaker in await asyncio.gather(*map(self._note_for_the_pause, members)) if speaker]
            await self._save_the_state()
            await asyncio.gather(*(self._mute_for_the_pause(speaker) for speaker in noted))
            self._quiet_since = time.time()
            await self._ask_mpd_or_later(self._pause_mpd, what="it is paused")
        return True

    async def _switch_the_zone_off(self, *, why: str) -> bool:
        """Every box in the zone to standby, the way the page switches one off; whether there was one.

        Each is released the way the page releases one box, under that box's page lock. A box
        playing on its own is not in the zone and is left alone, and the house's switch is not
        touched. Once the zone is empty a pause is over: each box keeps the level it was on, so
        the next time it is switched on it is heard at that level and never at the pause's zero.
        """
        # Under the pass's lock, which a pass holds while it takes a box in: read without it, a box
        # whose join was on the wire when the button was pressed joins a moment later and stays on.
        async with self._lock:
            members = [self._speakers[device_id] for device_id in list(self._joined) if device_id in self._speakers]
        if members:
            self.log("zone", f"{why}: switching every speaker in multiroom off")
        released = await asyncio.gather(*(self._release_one_of_the_zone(speaker, why=why) for speaker in members))
        async with self._lock:
            if not self._joined:
                await self._end_the_pause(number=None, why=why)
        return any(released)

    async def _release_one_of_the_zone(self, speaker: Speaker, *, why: str) -> bool:
        """One box released as the page releases one; one that does not answer is said, and counts as not."""
        try:
            async with self._page_lock(speaker.device_id):
                return await self._release_from_the_zone(speaker, said=f"was switched off ({why})")
        except Exception as exc:  # noqa: BLE001 - one box that does not answer must not keep the others on
            self.log("zone", f"{speaker.name}: not switched off ({type(exc).__name__})")
            return False

    async def _switch_off_when_idle(self) -> None:
        """Switch every box in multiroom off once the house has stood idle for the configured time.

        Idle is paused, or an own channel stopped at its end: either way the boxes stand on and play
        nothing. The clock of a pause starts when it began; that of an ended channel when the watch
        first saw it ended. An idle time of 0 is never. It is a preference, read again at every look,
        so a change - to or from never included - holds from the next one.
        """
        ran_out_since: float | None = None
        while True:
            idle_s = self._preferences.idle_off_min * self.idle_minute_s
            await asyncio.sleep(max(IDLE_LOOK_FLOOR_S, min(IDLE_LOOK_S, idle_s / 4)) if idle_s > 0 else IDLE_LOOK_S)
            idle_s = self._preferences.idle_off_min * self.idle_minute_s
            if idle_s <= 0:
                ran_out_since = None
                continue
            now = time.monotonic()
            ran_out_since = (ran_out_since or now) if await self._own_channel_ran_out() else None
            since = self._paused_at if self._paused_at is not None else ran_out_since
            if since is None or not self._joined or now - since < idle_s:
                continue
            ran_out_since = None
            await self._switch_the_zone_off(why=f"idle for {idle_s:g} s")

    async def _own_channel_ran_out(self) -> bool:
        """Whether the MPD channel the house is on has played to its end and stopped there.

        A paused channel has not ended, and an MPD that does not answer says nothing either way, so
        it counts as not ended: switching the speakers off is the one outcome a wrong guess makes
        somebody notice.
        """
        async with self._mpd_lock.taken():
            if self._mpd_channel is None or self._mpd_paused is not None:
                return False
            try:
                async with asyncio.timeout(MPD_TIMEOUT_S):
                    status = await self._the_mpd_connection().status()
            except MpdError, OSError:
                return False
        return status.ran_out()

    async def _note_for_the_pause(self, speaker: Speaker) -> Speaker | None:
        """Note the level this box is on, unless it has a note already; the box, or None when it has none.

        Read from the box rather than taken from what it last reported, because a report can be a
        quarter of a second late. One that cannot be read is taken from the last report; with
        neither, the box is not muted, because a level nobody knows is a level nobody can put back.
        """
        device_id = speaker.device_id
        if device_id in self._muted:
            return speaker
        try:
            level = await self.ports.read_volume(speaker.ip)
        except Exception as exc:  # noqa: BLE001 - the last report is the fallback, so this must not raise
            self.log("zone", f"{speaker.name}: volume not read for the pause ({type(exc).__name__})")
            level = -1
        if level < 0:
            reported = self._house_volume.level_of(device_id)
            level = -1 if reported is None else reported
        if level < 0:
            self.log("zone", f"{speaker.name}: its level is not known, so the pause leaves it as it is")
            return None
        self._muted[device_id] = level
        return speaker

    async def _mute_for_the_pause(self, speaker: Speaker) -> None:
        """One noted box to zero; the note stays, and a box that does not answer is said."""
        try:
            await self._write_volume(speaker, 0)
        except Exception as exc:  # noqa: BLE001 - one box that does not answer must not end the pause
            self.log("zone", f"{speaker.name}: not muted for the pause ({type(exc).__name__})")

    async def _pause_mpd(self) -> None:
        """Write down where the MPD channel has got to, then pause MPD there.

        The channel MPD holds, not the one recorded as on air: a start still in flight holds
        ``_mpd_lock`` until MPD has taken its channel, and only then is that the one to pause. A
        place that cannot be saved is still kept in memory, which is what the end of the pause reads.

        Asked with ``_mpd_lock`` held, and possibly later than the pause (``_ask_mpd_or_later``): a
        pause over by then pauses nothing, and one that ends while MPD is being paused has MPD
        play on.
        """
        number = self._mpd_channel
        if number is None or self._paused_at is None:
            return
        try:
            await self._write_down_the_place(number)
        except StoreError as exc:
            self.log("mpd", f"channel {number}: its place was not saved for the pause ({exc})")
        try:
            async with asyncio.timeout(MPD_TIMEOUT_S):
                await self._the_mpd_connection().pause()
        except (MpdError, OSError) as exc:
            await self._mpd_would_not(f"channel {number}", exc)
            return
        self._mpd_paused = number
        if self._the_pause_is_over():
            self._mpd_paused = None
            await self._resume_mpd(number)

    def _the_pause_is_over(self) -> bool:
        """Whether the house is not paused, or no longer: asked again after a wait for MPD."""
        return self._paused_at is None

    async def _ask_mpd_or_later(self, exchange: Callable[[], Awaitable[None]], *, what: str) -> None:
        """Ask MPD now, or, when it stays busy, once it is free: the caller holds the pass's lock.

        Everything the house does waits behind that lock, so it is not held while an MPD that
        answers nothing uses up its bounds. The later asking is a task kept with the channel starts,
        so a stop ends it; ``exchange`` looks for itself whether it is still wanted.
        """
        async with self._mpd_lock.taken_soon() as held:
            if held:
                await exchange()
                return
        self.log("mpd", f"mpd is busy; {what} once it is free")
        task = asyncio.create_task(self._ask_mpd_once_free(exchange), name=f"mpd, once free: {what}")
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(self._say_if_asking_mpd_later_failed)

    async def _ask_mpd_once_free(self, exchange: Callable[[], Awaitable[None]]) -> None:
        async with self._mpd_lock.taken():
            await exchange()

    def _say_if_asking_mpd_later_failed(self, task: asyncio.Task[None]) -> None:
        """One line for a later asking that raised; nothing else awaits the task. A cancel is a stop."""
        if not task.cancelled() and (failure := task.exception()) is not None:
            self.log(ERROR_KIND, f"asking mpd later: {type(failure).__name__}: {failure}")

    async def _end_the_pause(self, *, number: str | None, why: str) -> None:
        """Put every noted level back; a play of the MPD channel the pause holds goes back to its place.

        Called under the pass's lock, by whatever ends a pause. ``number`` is the channel the house
        goes on with: the one MPD holds is taken up again from its place, stepped back by the
        rewind; any other channel loads MPD afresh when it starts, and None (a step inside the MPD
        channel) has moved MPD on already.
        """
        if self._paused_at is None:
            return
        self._paused_at = None
        self._quiet_since = None
        paused, self._mpd_paused = self._mpd_paused, None
        if paused is not None and paused == number:
            await self._ask_mpd_or_later(partial(self._resume_mpd, paused), what="it plays on")
        await self._put_the_paused_levels_back()
        self.log("zone", f"{why}: the pause is over")

    async def _resume_mpd(self, number: str) -> None:
        """MPD back at its place in that channel, less the rewind, and playing; with ``_mpd_lock`` held.

        Not when the house is paused again by the time MPD is free, or MPD holds another channel.
        """
        if self._mpd_channel != number or self._paused_at is not None:
            return
        try:
            async with asyncio.timeout(MPD_TIMEOUT_S):
                await self._the_mpd_connection().resume_at(self._where_to_come_back_to(number))
        except (MpdError, OSError) as exc:
            await self._mpd_would_not(f"channel {number}", exc)

    def _a_wake_ends_the_pause(self, device_id: str) -> None:
        """A box was switched on while the house is paused: the pause ends.

        Not for a box out of multiroom: what woke it is the station the house handed it. A console
        the house may not touch is never heard here, because nothing observes it.
        """
        if self._paused_at is not None and device_id not in self._out_of_multiroom:
            self._end_the_pause_soon(why=f"{self._name(device_id)} was switched on")

    def _a_hand_ends_the_pause(self, device_id: str, *, at: float) -> bool:
        """A person turned a box the pause holds at zero: the pause ends. Whether this was the first press.

        The first one brings the old levels back and moves nothing. The reports after it, which can
        come before the levels are back, are ``_the_hand_moves_it``'s.
        """
        if self._quiet_since is None or at < self._quiet_since or not self._held_by_the_pause(device_id):
            return False
        first = device_id not in self._turned
        self._turned.add(device_id)
        self._end_the_pause_soon(why=f"{self._name(device_id)} was turned by hand")
        return first

    def _the_hand_moves_it(self, device_id: str, turned_by: int | None, *, at: float) -> None:
        """A report after the one that ended the pause: the box's own level moves by what the hand did.

        A held key goes on reporting while the level is on its way back, so each report is given to
        whatever still has to be written:

        - the note, while there is one: the write that is out, or still to come, ends at the note;
        - a write of its own, when the note is gone but the box has not named our level yet: our
          write went over this press, or was there first and the second one changes nothing. The
          same while an earlier press still waits behind the write that is out: it is written from
          that write's level, and would go over this one;
        - nothing, once the box has named our level: from then on the hand moves it by itself.

        A report with no known level before it has no length, and moves nothing.
        """
        if device_id in self._muted:
            if turned_by:
                self._muted[device_id] = stepped(self._muted[device_id], turned_by)
                self._queue_the_state()
        elif self._house_volume.write_is_out(device_id, at=at) or self._a_step_waits_behind_a_write(device_id):
            if turned_by:
                self._house_steps[device_id] = self._house_steps.get(device_id, 0) + turned_by
                self._write_the_house_steps(device_id)
        else:
            self._turned.discard(device_id)

    def _a_step_waits_behind_a_write(self, device_id: str) -> bool:
        """Whether this box is being written and has a further step queued, to be taken from that level."""
        return device_id in self._house_steps and device_id in self._house_targets

    def _end_the_pause_soon(self, *, why: str) -> None:
        """End the pause on a task of its own, with MPD going on from its place.

        Asked from the reader, which must never wait, and the end of the pause takes the pass's
        lock. Asked twice before the first has it, the second finds no pause and says nothing.
        """
        task = asyncio.create_task(self._end_the_pause_once_free(why=why), name=f"end of the pause: {why}")
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        task.add_done_callback(self._say_if_ending_the_pause_failed)

    def _say_if_ending_the_pause_failed(self, task: asyncio.Task[None]) -> None:
        """One line for an end of the pause that raised; nothing else awaits the task. A cancel is a stop."""
        if task.cancelled():
            return
        failure = task.exception()
        if failure is not None:
            self.log(ERROR_KIND, f"ending the pause: {type(failure).__name__}: {failure}")

    async def _end_the_pause_once_free(self, *, why: str) -> None:
        """Take the pass's lock and end the pause; the MPD channel it holds is taken up again."""
        async with self._lock:
            await self._end_the_pause(number=self._mpd_paused, why=why)

    async def _put_the_paused_levels_back(self) -> None:
        """Every noted level back at once; a box that does not answer is put back by a later pass.

        A box whose fade is still waiting to climb (it joined a moment before the pause ended) is
        left to it: put back here, the climb would then start again from zero.
        """
        notes = [
            (self._speakers[device_id], level)
            for device_id, level in self._muted.items()
            if device_id in self._speakers and not self._fade_is_running(device_id)
        ]
        await asyncio.gather(*(self._put_one_back(speaker, level) for speaker, level in notes))
