"""The service itself: what has to be true before the first event, and the workers after it.

The top of the chain, and the smallest class in it. Holding a house is eight workers and the page
over the eleven classes below, so what is left here is starting them and the order of the start-up - which is not
arbitrary at any step: the state comes back before any volume is put back and the registry before
it again, because a level is remembered against a device id and only the registry says where that
is; the channel list is read before the registry so an unusable one stops the service here rather
than once a speaker wakes; and the first pass runs only after every box has been asked what it is
playing.

All of it runs on the house database, which is opened before any of it and closed after the
stand-down: the database is what a refusal to start is about, and the stand-down still writes to it.

The stand-down is in a ``finally``. Leaving a real speaker in a zone whose master has gone is the
one outcome that needs a person to undo it by hand. A stop arrives as a cancel of the hold (the
command turns SIGINT and SIGTERM into one), so it is the ``finally`` that runs, whatever the hold
was doing when the signal came.
"""

import asyncio
import time

from .page import PageAnswers

__all__ = ["ZoneService"]


class ZoneService(PageAnswers):
    """The service: one zone, the speakers that belong in it, and the switch above both."""

    async def run(self) -> None:
        """Hold the house until cancelled, on a store opened before anything is taken from it.

        The store is opened OUTSIDE the stand-down's ``try``: a database another service holds, or
        one that cannot be read, refuses the start before a port is bound or a speaker is touched,
        so there is nothing to stand down. It is closed LAST, because the stand-down still writes
        where MPD was.
        """
        await self.store.open(exclusive=True)
        try:
            await self._hold()
        finally:
            await self.store.close()

    async def _hold(self) -> None:
        """Hold the house until cancelled; the stand-down is in a ``finally``, as in the prototype.

        Leaving a real speaker in a zone whose master has gone is the one outcome that needs a
        person to undo it by hand. The command delivers SIGINT and SIGTERM here as a cancel, which
        no ``except Exception`` on the way can take, so a stop always reaches this block.
        """
        workers: list[asyncio.Task[None]] = []
        # Not one of the workers: the gather below waits for every worker before the stand-down,
        # and a page with a request open would hold the stand-down for up to PAGE_STOP_BOUND_S.
        page: asyncio.Task[None] | None = None
        try:
            # The reader BEFORE the start-up, because the observers start inside it (at the
            # registry read) and the start then asks every box what it is playing. A frame a box
            # sends while that answer is on the wire is the newer word, and the answer is dropped
            # only if the reader has counted that frame - so with the reader started afterwards, a
            # box switched off during the start was taken in on its stale answer. Nothing it reads
            # can arrive before the first observer exists, and everything it touches is set by then.
            workers.append(asyncio.create_task(self._read_what_the_speakers_say()))
            # Inside the try, because starting up is where the zone is FIRST taken: a stop that
            # lands in here - systemd stopping a service it has just started, or the first read
            # of a slow registry - would otherwise leave speakers in a zone and the ports bound.
            await self._start_up()
            page = asyncio.create_task(self._serve_the_page())
            workers += [
                asyncio.create_task(self._watch_the_switch()),
                asyncio.create_task(self._watch_the_preferences()),
                asyncio.create_task(self._poll_the_registry()),
                asyncio.create_task(self._reconcile_when_asked()),
                asyncio.create_task(self._complete_dialled_numbers()),
                asyncio.create_task(self._keep_the_library_current()),
                asyncio.create_task(self._carry_a_stop_from(page)),
                asyncio.create_task(self._switch_off_when_idle()),
            ]
            await asyncio.gather(*workers)
        finally:
            # First, before anything waits: the page answers until the very end, and a play it
            # started behind the clean-up below would be ended by nobody.
            self._stopping = True
            for worker in workers:
                worker.cancel()
            if page is not None:
                page.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            await self._stop_asking_the_levels()
            # Before the stand-down, which stops the master: a start still inside its wait would
            # otherwise be holding a source that the dissolve is about to take the zone out from
            # under, and it would go on fetching a station nobody is listening to.
            await self._stop_starting_channels()
            # A registry read a speaker document started in the background; nothing builds one
            # after the workers above, and a stop must not wait out a registry that went quiet.
            await self.locations.close()
            await self._stop_watching()
            try:
                await self._stand_down()
            finally:
                # Cancelled above, so it has been stopping while the house stood down.
                await self._let_the_page_go(page)

    async def _start_up(self) -> None:
        """Everything that has to be true before the first pass; the reader runs from the registry read on."""
        state = await self.store.load_state()
        self._now_on(state.channel, heard=None)
        self._believed = state.members
        self._muted = dict(state.muted)
        self._owed_volume = dict(state.owed_volume)
        self._out_of_multiroom = set(state.out_of_multiroom)
        # Where each MPD channel had got to. Nothing is said about it here: it is read the
        # moment somebody dials one of those channels, and a line per start about numbers
        # nobody has asked for would push the two that DO need saying off a short screen.
        self._positions = dict(state.positions)
        if state.out_of_multiroom:
            # Said out loud at every start. A box that is out of multiroom looks exactly like one
            # the zone cannot reach, and the difference is a decision somebody made days ago.
            self.log("zone", f"out of multiroom, from the last run: {self._names(state.out_of_multiroom)}")
        # Before the registry is read: which consoles may be watched is one of them, and the
        # registry read is where that is decided.
        self._take_the_preferences(await self.store.load_preferences())
        # At once rather than on the dialling worker's first turn: nobody can be mid-gesture before
        # the first event is read, and a digit read before that turn would be read on the options.
        self._settle_the_dial_numbers()
        self.policy.restore(state.members, at=time.time())
        self.log("state", f"{len(state.members)} member(s) remembered from the last run")
        # Before anything reads the registry: an unusable channel list must stop the service here,
        # not once a speaker wakes and there is nothing to play.
        self._channels = await self.store.load_channels()
        await self._resolve_the_remembered_library_number()
        # In the background and not awaited: the first document a speaker is shown for a relative
        # channel is absolute only once the bmx registry has named its base, and without this the
        # first station of every run built that document before anything had asked. A registry
        # that is slow or gone costs nothing here - the read is bounded, and the stand-down ends it.
        self.locations.warm()
        # Before the registry read starts the observers, because the reader is already running and
        # a press it reads asks whether the house is switched off: left at its default until the
        # end of the start, a press made at a box while the house is off would act. Read again
        # below, right before the first pass, since the asks in between can take seconds.
        self._on = await self.switch.is_on()
        await self._read_the_registry()
        # AFTER the registry, not before it: the saved state remembers a device id and a level, and
        # the address to send that level to is what the registry answers. Called any earlier it
        # walks the same notes and skips every one of them for want of a speaker, while reading
        # like the thing that undoes a service killed mid-join. It has to be here rather than left
        # to the pass, because the pass gives up above its own call to this when the switch is off
        # or the ports are busy - so with the house switched off a box would stay at zero.
        await self._put_back_any_volume_we_took_away()
        await self._seed_the_channels()
        await self._ask_the_speakers_what_they_are_playing()
        self._on = await self.switch.is_on()
        await self._reconcile()
