"""The house's web page as the service sees it: what it may ask, and the worker that serves it.

Eleventh in the chain, above the keys and below the service that starts it.
A read is answered from the state the service keeps or by a store call through the worker, and every
such call is bounded, so a database that hangs answers the page "busy" while the zone, its clock and
its frames go on. A play and a step go the way a number dialled at a speaker goes, with no speaker
to take in, as tasks of the service: a browser that goes away does not undo what was tapped in it.

The worker can never stand the house down: a page that cannot listen
is said once and the house runs on without it. Only the service's own stop, when its signal lands
in the page, is carried on to the hold, which stands the house down as for a stop anywhere else.
Nor can it delay the stand-down: it is let go after it, within ``PAGE_STOP_BOUND_S``.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from ...domain.browse import (
    PAGE_ROWS,
    SEARCH_ROWS,
    BoxReading,
    NowOn,
    PageStatus,
    PlayAnswer,
    PlayOutcome,
    SpeakerMode,
    SpeakerPower,
    SpeakerRefusal,
    SpeakerRefusedError,
    speaker_lines,
)
from ...domain.channellist import reserved_for_the_library
from ...domain.housesettings import house_settings
from ...domain.housevolume import mean_level
from ...domain.library import fallback_direction
from ...domain.preferences import PreferenceSource, checked
from ..errors import DialsBusyError, DialsStoppedError, PageServerError
from ..ports import PAGE_STOP_BOUND_S
from .keys import KeyReading
from .state import PageWait

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine
    from typing import Any

    from ...domain.browse import SearchHit, ShelfFilter, ShelfPage, ShelfSummary
    from ...domain.channellist import Channel
    from ...domain.favourites import Favourite, FavouriteRow
    from ...domain.housesettings import HouseSettings
    from ...domain.library import LibraryPick, Shelf
    from ...domain.preferences import PreferenceName
    from ...domain.speakers import Speaker
    from .dialling import Dial

__all__ = ["MAX_PAGE_DIALS", "PAGE_READ_BOUND_S", "PageAnswers", "bounded"]

PAGE_READ_BOUND_S: Final = 5.0
"""How long one page read waits for the store: a library update holds the store thread about a
second, a database host that went away far longer, and a page waiting past this is told busy."""

MAX_PAGE_DIALS: Final = 4
"""How many plays and steps the page may have under way at once: each may keep asking stations on
the internet for seconds, and one host in the house's network must not be able to pile them up."""


async def bounded[T](awaitable: Awaitable[T], *, seconds: float = PAGE_READ_BOUND_S) -> T:
    """``awaitable``'s answer, or ``TimeoutError`` once ``seconds`` have passed.

    A queued write outlives the timeout (the store worker shields it), so "busy" on a write means
    "not confirmed", not "not done".
    """
    async with asyncio.timeout(seconds):
        return await awaitable


class PageAnswers(KeyReading):
    """The ``HouseFace`` the page server is handed, and the worker that serves it."""

    async def page_status(self) -> PageStatus:
        """One bound over both reads it makes, so the status answers busy within ``PAGE_READ_BOUND_S``."""
        return await bounded(self._page_status())

    async def _page_status(self) -> PageStatus:
        library = await self.store.library_status()
        boxes = {device_id: self._box_reading(speaker) for device_id, speaker in self._speakers.items()}
        for device_id, console in self._held_aside.items():
            boxes.setdefault(
                device_id, BoxReading(name=console.name, power=SpeakerPower.UNKNOWN, volume=None, protected=True)
            )
        return PageStatus(
            library=library,
            house_on=self._on,
            paused=self._paused_at is not None,
            now=await self._what_is_on(),
            speakers=speaker_lines(boxes, joined=self._joined.keys(), out_of_multiroom=self._out_of_multiroom),
            volume=self._volume_in_multiroom(),
            volume_step=self.options.web_volume_step,
            play_bound_s=self._page_dial_bound_s(),
        )

    def _box_reading(self, speaker: Speaker) -> BoxReading:
        """One box for the page: on or in standby by the last source it named, and its level while on.

        A box fading in is shown at the level it is going to, as the house volume counts it.
        """
        if self._is_protected(speaker):
            return BoxReading(name=speaker.name, power=SpeakerPower.UNKNOWN, volume=None, protected=True)
        power = self._power_for_the_page(speaker.device_id)
        level = self._muted.get(speaker.device_id, self._house_volume.level_of(speaker.device_id))
        return BoxReading(name=speaker.name, power=power, volume=level if power is SpeakerPower.ON else None)

    async def shelves(self) -> tuple[ShelfSummary, ...]:
        return await bounded(self.store.library_shelves(order=self.options.shelf_order))

    async def shelf_page(self, shelf: Shelf, *, only: ShelfFilter, after: int) -> ShelfPage | None:
        call = self.store.shelf_page(shelf, only=only, after=after, limit=PAGE_ROWS, order=self.options.shelf_order)
        return await bounded(call)

    async def search(self, folded: str) -> tuple[SearchHit, ...]:
        return await bounded(self.store.search_library(folded, limit=SEARCH_ROWS, order=self.options.shelf_order))

    def house_channels(self) -> tuple[Channel, ...]:
        return self._channels.channels

    async def favourites(self) -> tuple[FavouriteRow, ...]:
        return await bounded(self.store.favourites())

    async def add_favourite(self, favourite: Favourite) -> None:
        await bounded(self.store.add_favourite(favourite, now=datetime.now(UTC)))

    async def remove_favourite(self, favourite: Favourite) -> None:
        await bounded(self.store.remove_favourite(favourite))

    def settings(self) -> HouseSettings:
        return house_settings(
            in_use=self._preferences,
            configured=self.options.preferences,
            set_by=self._set_by,
            speakers={**self._held_aside, **self._speakers}.values(),
        )

    async def set_setting(self, name: PreferenceName, value: object, *, asked_by: str) -> HouseSettings:
        """Checked before it is stored, and taken in at once rather than at the next poll of the rows.

        One bound over the write and the read behind it. Past it the write stays queued, and the
        poll takes the row in.
        """
        held = checked(name, value)
        await bounded(self._stored(self.store.set_preferences({name: held}, source=PreferenceSource.APP)))
        self.log("page", f"page: {asked_by} set {name}")
        return self.settings()

    async def reset_setting(self, name: PreferenceName, *, asked_by: str) -> HouseSettings:
        """Bounded and taken in as :meth:`set_setting`; one already the configuration's says nothing."""
        if await bounded(self._stored(self.store.unset_preference(name))) is not None:
            self.log("page", f"page: {asked_by} put {name} back to the configured value")
        return self.settings()

    async def _stored[T](self, write: Awaitable[T]) -> T:
        """What ``write`` answers, once the rows behind it are what the service runs on."""
        answer = await write
        self._take_the_preferences(await self.store.load_preferences())
        return answer

    async def play(self, number: str, *, asked_by: str) -> PlayAnswer | None:
        return await self._asked_by_the_page(
            lambda: self._until_ended(self._a_dial(None, number, asked_by=asked_by), self._play), number=number
        )

    async def step(self, steps: int, *, asked_by: str) -> PlayAnswer:
        """A step takes its place among the wishes at the tap, as a play does; its number it learns later."""
        return await self._asked_by_the_page(
            lambda: self._until_ended(
                self._a_dial(None, "", asked_by=asked_by), lambda dial: self._step_the_house(dial, steps=steps)
            ),
            number=self._channel or "",
        )

    async def _until_ended[T: PlayAnswer | None](
        self, dial: Dial, ask: Callable[[Dial], Coroutine[Any, Any, T]]
    ) -> T | PlayAnswer:
        """What comes of a play or step, or what ended it first: a later wish, or the page's Off.

        Until its booking begins it is ended by a cancel (``_end_page_waits``), which reaches it
        wherever it waits, so it answers and gives up its place at once. An Off that comes during
        the booking cuts nothing short and is still what the answer says.
        """
        if (task := asyncio.current_task()) is None:
            raise RuntimeError("a play or step of the page runs as a task of its own")
        named = self._channels.by_number(dial.number)
        wait = PageWait(task, number=dial.number, name=None if named is None else named.name)
        self._page_waits[dial.ticket] = wait
        try:
            answer = await ask(dial)
        except asyncio.CancelledError:
            outcome = self._ended(dial) if wait.ended else None
            if outcome is None:
                raise  # the service is stopping
            return PlayAnswer(outcome=outcome, number=wait.number or self._channel or "", name=wait.name)
        finally:
            self._page_waits.pop(dial.ticket, None)
        if answer is None or not self._stopped_since(dial):
            return answer
        return PlayAnswer(outcome=PlayOutcome.STOPPED, number=answer.number, name=answer.name)

    def _end_the_page_s_earlier_wishes(self) -> None:
        """A pause or a power off ends every play and step the page was asked for before it.

        Whether or not it changes anything: a play tapped while nothing was playing would otherwise
        start the house after it. The house switch is not the page's to write (it is the operator's,
        ``switch`` at the command line), so this count is what tells a waiting play it was stopped.
        """
        self._dials_asked += 1
        self._page_off_at = self._dials_asked
        self._end_page_waits(before=self._page_off_at)

    async def pause(self, *, asked_by: str) -> bool:
        """The page's Stop: every box in the zone muted and MPD paused; whether anybody was listening."""
        self._end_the_page_s_earlier_wishes()
        paused = await bounded(self._pause_the_house())
        if paused:
            self.log("page", f"page: {asked_by} paused the house")
        return paused

    async def all_off(self, *, asked_by: str) -> bool:
        """The page's power button: every box in multiroom to standby; whether there was one.

        The switch stays as it is, and a box playing on its own is left alone.
        """
        self._end_the_page_s_earlier_wishes()
        changed = await bounded(self._switch_the_zone_off(why=f"the page, asked by {asked_by}"))
        if changed:
            self.log("page", f"page: {asked_by} switched every speaker in multiroom off")
        return changed

    async def speaker_power(self, device_id: str, *, on: bool, asked_by: str) -> bool:
        """Switch one box on or off; whether that changed anything. One try, bounded like a read."""
        speaker = self._speaker_for_the_page(device_id)
        changed = await bounded(self._switch_one(speaker, on=on, asked_by=asked_by))
        if on and changed:
            self._a_wake_ends_the_pause(device_id)
        return changed

    async def speaker_mode(self, device_id: str, *, mode: SpeakerMode, asked_by: str) -> bool:
        """Put one box in multiroom or on its own; whether that changed anything. One bounded try."""
        speaker = self._speaker_for_the_page(device_id)
        slept = self.policy.is_asleep(device_id)
        changed = await bounded(self._put_in_mode(speaker, mode=mode, asked_by=asked_by))
        if slept and changed and mode is SpeakerMode.MULTIROOM:
            self._a_wake_ends_the_pause(device_id)
        return changed

    def speaker_turn(self, device_id: str, step: int, *, asked_by: str) -> None:
        """Turn one box up or down; refused while it is off or has named no source yet."""
        speaker = self._speaker_for_the_page(device_id)
        if self._power_known(speaker) is SpeakerPower.STANDBY:
            raise SpeakerRefusedError(SpeakerRefusal.OFF, device_id)
        self._one_box_stepped(device_id, step, asked_by=asked_by)

    def _speaker_for_the_page(self, device_id: str) -> Speaker:
        """The box the page names, or the refusal that says why the house sends it nothing."""
        if device_id in self._held_aside:
            raise SpeakerRefusedError(SpeakerRefusal.PROTECTED, device_id)
        speaker = self._speakers.get(device_id)
        if speaker is None:
            raise SpeakerRefusedError(SpeakerRefusal.NO_SUCH_SPEAKER, device_id)
        if self._is_protected(speaker):
            raise SpeakerRefusedError(SpeakerRefusal.PROTECTED, device_id)
        return speaker

    def turn(self, step: int, *, asked_by: str) -> bool:
        """Refused when nobody is in multiroom. A speaker that is off is owed only a step somebody can hear."""
        if not self._in_multiroom():
            return False
        self._house_stepped(None, step, peer=asked_by)
        return True

    def _volume_in_multiroom(self) -> int | None:
        """The mean of the speakers in multiroom, one that is fading in counted at the level it is going to."""
        levels = (
            self._muted.get(device_id, self._house_volume.level_of(device_id)) for device_id in self._in_multiroom()
        )
        return mean_level([level for level in levels if level is not None])

    async def _asked_by_the_page[T](self, ask: Callable[[], Coroutine[Any, Any, T]], *, number: str) -> T | PlayAnswer:
        """Run ``ask`` as a task of its own and wait for it, a bounded while; it goes on if nobody waits.

        A browser that goes away, or an asking that takes longer than the bound, ends the waiting
        and not the dial: the person did tap. Only the service's stop ends the task, with the
        channel starts it is kept among - and once that stop has begun nothing new is taken,
        because nobody would end it.
        """
        if self._stopping:
            raise DialsStoppedError("the service is stopping")
        if len(self._page_dials) >= MAX_PAGE_DIALS:
            raise DialsBusyError("too many plays and steps under way from the page")
        task = asyncio.create_task(ask())
        for held in (self._starting, self._page_dials):
            held.add(task)
            task.add_done_callback(held.discard)
        try:
            done, _ = await asyncio.wait({task}, timeout=self._page_dial_bound_s())
        except asyncio.CancelledError:
            task.add_done_callback(self._say_if_a_page_dial_failed)
            raise
        if not done:
            task.add_done_callback(self._say_if_a_page_dial_failed)
            return PlayAnswer(outcome=PlayOutcome.STILL_ASKING, number=number, name=None)
        if task.cancelled():
            raise DialsStoppedError("the service is stopping")
        return task.result()

    def _page_dial_bound_s(self) -> float:
        """The longest a play may take while everything it waits for keeps its own bound."""
        stations = self.options.library_fallback_tries + 1
        return self.options.library_no_audio_s * stations + PAGE_READ_BOUND_S

    def _say_if_a_page_dial_failed(self, task: asyncio.Task[object]) -> None:
        """One line for a dial that raised after its request had gone; before that, the request says it."""
        if not task.cancelled() and (failure := task.exception()) is not None:
            self.log("page", f"page: a play nobody waited for failed: {type(failure).__name__}: {failure}")

    async def _play(self, dial: Dial) -> PlayAnswer | None:
        """One number from the page: resolved, asked for audio when it is the library's, and booked.

        The ticket was taken at the tap, before anything here waits, so the later of two taps wins
        however long either takes. Whether the house is on is read from the switch ROW, never from
        what the service has acted on: that follows up to ``switch.poll_s`` later, and Off and then
        Play inside it would book the station and then go silent.
        """
        dial = replace(dial, switch_on=not await bounded(self.switch.is_on()))
        if reserved_for_the_library(dial.number):
            pick = await self._picked_for_the_page(dial)
            return None if pick is None else await self._hear_and_book(dial, pick)
        channel = self._channels.by_number(dial.number)
        return None if channel is None else await self._dialled_house_number(dial, channel)

    async def _picked_for_the_page(self, dial: Dial) -> LibraryPick | None:
        """The station a library number names, marked as the zone's latest wish; None, unsaid, for none.

        Not ``_library_number_named``: that says in the log what a dialled number did not find, and
        the page says it to the person. A line per request would let one host fill the log.
        """
        pick = await bounded(self.store.resolve_library(dial.number, order=self.options.shelf_order))
        if pick is not None:
            self._note_for_the_page(dial, pick.station.name)
            self._a_number_named(dial.ticket, audience=dial.audience, heading_for=pick.permanent)
        return pick

    async def _step_the_house(self, dial: Dial, *, steps: int) -> PlayAnswer:
        """One step from the page, taken from where the step before it is heading.

        The lock is held until the step knows where it leads and no further: the asking of a
        library station and the booking run outside it, or five quick taps would each wait out the
        station, or the busy zone, before. A house number is named as the latest wish before
        anything waits, so the next step, which enters the lock after that, starts from it.
        """
        async with self._page_steps:
            if not await bounded(self.switch.is_on()):
                return PlayAnswer(outcome=PlayOutcome.SWITCHED_OFF, number=self._channel or "", name=None)
            led_to = await self._where_a_step_leads(None, steps, dial=dial)
            if isinstance(led_to, PlayAnswer):
                return led_to
            dial = replace(dial, number=led_to, direction=fallback_direction(steps))
            channel = self._channels.by_number(led_to)
            pick = None if channel is not None else await self._picked_for_the_page(dial)
        if channel is not None:
            return await self._dialled_house_number(dial, channel)
        if pick is None:
            return PlayAnswer(outcome=PlayOutcome.NOWHERE, number=self._channel or "", name=None)
        return await self._hear_and_book(dial, pick)

    async def _what_is_on(self) -> NowOn:
        """The number the house is on, its name, and for a library station the station and its shelf.

        The station on air is known by its permanent number (``heard.number``), which the library
        is asked again for its id and shelf. An update since may have retired that station, and its
        number then resolves to the shelf's #1 while the retired one plays on: an answer naming
        another station than its own is no answer, and the page is told no station rather than
        one a heart would star in its place.
        """
        number = self._channel
        if number is None:
            return NowOn(number=None, name=None, station=None, shelf=None)
        heard = self._library_channel
        if heard is None:
            channel = self._channels.by_number(number)
            return NowOn(number=number, name=None if channel is None else channel.name, station=None, shelf=None)
        pick = await self.store.resolve_library(heard.number, order=self.options.shelf_order)
        if pick is None or pick.permanent != heard.number:
            return NowOn(number=heard.number, name=heard.name, station=None, shelf=None)
        return NowOn(number=heard.number, name=heard.name, station=pick.station.id, shelf=pick.shelf)

    async def _serve_the_page(self) -> None:
        """Serve the page until the service stops; raise nothing but the service's stop (``ports.is_a_stop``)."""
        access = self.options.page_access
        if not access.page_is_on:
            self.log("page", "page: off - web.allowed_subnets names no subnet")
            return
        address = self.options.page_address
        try:
            server = self.ports.open_page_server(address=address, access=access, house=self, log=self.log)
            await server.serve()
        except PageServerError as exc:
            self.log("page", f"page: not served, the house runs on without it: {exc}")
        except Exception as exc:  # the page must never end the hold, only a stop may; named in the line
            if self.ports.is_a_stop(exc):
                raise  # the service is being stopped: _carry_a_stop_from takes it to the hold
            self.log("page", f"page: not served, the house runs on without it: {type(exc).__name__}: {exc}")

    async def _carry_a_stop_from(self, page: asyncio.Task[None]) -> None:
        """Raise, among the hold's workers, a stop that ended the page; return when the page ends any other way.

        The page is not one of the workers the hold gathers, so that it cannot delay the stand-down;
        a stop it let out would otherwise end the page's task alone, and the house would run on
        until systemd's KILL with its zone never dissolved. Raised here, it ends the hold the way a
        stop that lands in any worker does.
        """
        await asyncio.wait({page})
        if not page.cancelled() and (stop := page.exception()) is not None:
            raise stop

    async def _let_the_page_go(self, page: asyncio.Task[None] | None) -> None:
        """Wait for the page the caller already cancelled, at most ``PAGE_STOP_BOUND_S`` and a second.

        Never cancelled a second time: a second cancel would cut uvicorn's graceful stop short and
        leave its server running. ``asyncio.wait`` rather than ``await page``, because it never
        re-raises, so the page's own end cannot skip what the caller does next.
        """
        if page is None:
            return
        done, _ = await asyncio.wait({page}, timeout=PAGE_STOP_BOUND_S + 1.0)
        if not done:
            self.log("page", f"page: still stopping after {PAGE_STOP_BOUND_S + 1.0:g} s; the house is stood down")
