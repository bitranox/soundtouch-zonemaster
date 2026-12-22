"""The station library: kept current once a day, and never at the zone's expense.

Between the channel list and the speakers in the chain, because a library number is a channel the
house can dial and the speakers above read nothing of it yet. What lives here is the worker that
keeps the library in the house database current; the library itself lives only there, and the
service holds none of it in memory.

The update is three steps with three owners. Asking the data repo which commit is newest and
downloading its archive run on this loop, each under its own asyncio deadline (the settings
``library.latest_deadline_s`` and ``library.download_deadline_s``), so a stop ends them at once.
Replacing the library is ONE transaction on the store's thread, because reading tens of thousands
of lines and numbering them would stall the loop that times the zone. Every outcome is one log
line, and an update is attempted once a day, so a data repo that is down costs the house one line
a day and nothing else.
"""

import asyncio
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ...domain.channellist import Channel, reserved_for_the_library
from ...domain.enums import ChannelKind
from ...domain.library import MAX_BAD_FRACTION, is_stale, seconds_until_minute, update_minute_for
from ...domain.logfn import ERROR_KIND
from ..errors import LibraryFetchError, StoreError
from ..ports import ProbeVerdict
from .channels import ChannelBook

if TYPE_CHECKING:
    from ...domain.library import LibraryPick, LibraryReport

__all__ = ["LibraryBook"]

_SHORT_SHA = 7


class LibraryBook(ChannelBook):
    """The worker that keeps the house's station library current."""

    async def _keep_the_library_current(self) -> None:
        """Update at start when the library is missing or a day old, then daily at the house's minute.

        "At start" is ``library.settle_s`` after it: the start is when the house is busiest, and the
        replace holds the store's one thread for about a second, which every dial and save would
        queue behind.
        """
        await asyncio.sleep(self.options.library_settle_s)
        await self._update_the_library(only_when_due=True)
        while True:
            await asyncio.sleep(self._seconds_to_the_next_update(datetime.now().astimezone()))
            await self._update_the_library()

    def _seconds_to_the_next_update(self, now: datetime) -> float:
        """The daily loop's wait from ``now``: to ``library.update_minute``, or the device id's minute when unset."""
        minute = self.options.library_update_minute
        if minute is None:
            minute = update_minute_for(self.options.device_id)
        return seconds_until_minute(now, minute)

    async def _update_the_library(self, *, only_when_due: bool = False) -> None:
        """One update: nothing when the data repo is where the house already is, else replace.

        ``only_when_due`` is the start's question: a library loaded within the day is left alone.
        A refusal of any kind - the store unable to say which library it holds, the data repo
        unreachable, an archive over the cap, one the store will not take - is one line naming what
        the house keeps, and the library stays as it was. So is an exception of any other type,
        named by its type as well, because it is one nobody foresaw. No ``Exception`` leaves here:
        the worker runs beside the zone, and an error leaving it would stand the house down. A stop
        (``CancelledError``) and the other ``BaseException`` kinds still pass through.
        """
        keeping = "the library it holds"
        try:
            status = await self.store.library_status()
            if only_when_due and status is not None and not is_stale(status.loaded_at, now=datetime.now(UTC)):
                return
            keeping = status.sha[:_SHORT_SHA] if status is not None else "no library yet"
            sha = await self._library.latest()
            if status is not None and status.sha == sha:
                self.log("library", f"still at {sha[:_SHORT_SHA]}, nothing to update")
                return
            report = await self._download_and_replace(sha)
        except (LibraryFetchError, StoreError) as exc:
            self.log("library", f"not updated, keeping {keeping}: {exc}")
            return
        except Exception as exc:  # noqa: BLE001 - the worker must outlive any one attempt; named in the line
            self.log("library", f"not updated, keeping {keeping}: {type(exc).__name__}: {exc}")
            return
        self.log(
            "library",
            f"{report.stations} stations from {sha[:_SHORT_SHA]}, {report.numbers_given} new numbers, "
            f"{report.bad_lines} bad lines",
        )
        if report.new_countries:
            # Said by name because they are never changed again: a house_countries set too late
            # shows here, on the day it happened.
            given = ", ".join(one.text() for one in report.new_countries)
            self.log("library", f"country numbers given for good: {given}")
            if not self.options.shelf_order.house_countries:
                # Not refused: no house countries is a house's own choice, but it decides for good.
                self.log(
                    "library", "country numbers given by station count, because library.house_countries is not set"
                )
        if report.house_countries_without_number:
            # A typo, a code the data spells otherwise, or a country listed after every key was
            # given has no country shelf; said on every update that loads a library, because
            # nothing else would ever show it.
            missing = ", ".join(report.house_countries_without_number)
            self.log("library", f"house countries with no country number: {missing}")

    async def _download_and_replace(self, sha: str) -> LibraryReport:
        """Download commit ``sha`` into a staging directory and hand it to the store; remove it after.

        The directory is the system's temporary one rather than one beside the database, because a
        PostgreSQL house has no database file to stand beside. It is left in place in exactly one
        case: a stop that lands while the store is reading it. The store's write is not taken back
        by a stop (``ServiceStore``), and removing its input from under it would turn a clean stop
        into an error line; the system's temporary directory is cleared without us.
        """
        try:
            staging = Path(tempfile.mkdtemp(prefix="zonemaster-library-"))
        except OSError as exc:
            # A full /tmp or a tmpfs out of inodes: the same "not updated" as any other refusal.
            message = f"no staging directory for the download: {exc.strerror or type(exc).__name__}"
            raise LibraryFetchError(message) from exc
        archive = staging / f"{sha}.tar.gz"
        try:
            await self._library.download(sha, archive)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        try:
            report = await self.store.replace_library(
                archive,
                sha=sha,
                order=self.options.shelf_order,
                max_bad_fraction=MAX_BAD_FRACTION,
                max_unpacked_bytes=self.options.library_unpacked_cap_bytes,
            )
        except asyncio.CancelledError:
            raise
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        shutil.rmtree(staging, ignore_errors=True)
        return report

    async def _library_number_named(
        self, number: str, *, said: str, ticket: int, audience: str | None
    ) -> LibraryPick | None:
        """The library station a dialled number names, marked as the latest wish; None, said, when there is none.

        Resolved through the store, never the house list. A number that names a station is a wish
        from the moment it resolves, so it is marked (``ticket``, for its ``audience``) before the
        station is asked: a number dialled earlier for the same audience and still being asked
        then gives way to it. One that names nothing is marked nothing, and leaves an earlier one be.
        """
        pick = await self._library_pick(number, why=said)
        if pick is None:
            self.log("dial", f"{said}: no such channel, doing nothing")
            return None
        self._a_number_named(ticket, audience=audience, heading_for=pick.permanent)
        return pick

    def _a_number_named(self, ticket: int, *, audience: str | None, heading_for: str | None) -> None:
        """A completed number named a channel: it is now ``audience``'s latest wish, unless a later one already is.

        ``heading_for`` is the permanent number of a library station about to be asked, which a
        step for the same audience moves on from; None for a house channel, which is booked at once.
        """
        if ticket < self._dial_named_at.get(audience, 0):
            return
        self._dial_named_at[audience] = ticket
        if audience is None:
            self._end_page_waits(before=ticket)
        if heading_for is None:
            self._heading_for.pop(audience, None)
        else:
            self._heading_for[audience] = heading_for

    def _end_page_waits(self, *, before: int) -> None:
        """End every play and step of the page a later wish has overtaken or a pause or power off has ended.

        At once, whatever it waits for: a station's answer, the store, or the pass that holds the
        zone while it takes a box in. It can only end in "overtaken" or "stopped", and until
        then it holds one of the page's few places, which the next tap needs. One whose booking has
        begun is no longer among them.
        """
        for ticket in [ticket for ticket in self._page_waits if ticket < before]:
            wait = self._page_waits.pop(ticket)
            wait.ended = True
            wait.task.cancel()

    async def _a_station_that_gives_audio(
        self, pick: LibraryPick, *, said: str, otherwise: str, direction: int = 1
    ) -> Channel | None:
        """``pick``'s station when it gives audio, else the next of its shelf that does; None when none does.

        Every library station is asked BEFORE anything plays it: a station gone quiet since the
        night's curation would otherwise switch every room to silence, and the master's own fetch
        plays whatever arrives after ten seconds. When it gives no audio, the next stations of the
        same shelf are asked in turn - backwards when ``direction`` is -1, a previous having led here
        (rank 267) - at most ``library.fallback_tries`` of them, so the wait is at
        most ``library.no_audio_s`` times one more than that. One line says what was found, which
        way it went, prefixed by ``said``; ``otherwise`` is what the house does when nothing answers.
        """
        channel = _channel_of(pick)
        if channel is None:
            self.log("dial", f"{said}: library {pick.permanent} has no address the house can play; {otherwise}")
            return None
        verdict = await self.probe(channel.url, deadline_s=self.options.library_no_audio_s)
        if verdict is ProbeVerdict.AUDIO:
            self.log("dial", f"{said}: library {pick.permanent} {pick.station.name}")
            return channel
        gave_none = f"{said}: library {pick.permanent} {pick.station.name} gives no audio ({verdict})"
        instead, tried = await self._a_station_that_plays_instead(pick, direction=direction)
        if instead is None:
            more = f", nor did {tried} more on its shelf" if tried else ""
            self.log("dial", f"{gave_none}{more}; {otherwise}")
            return None
        self.log("dial", f"{gave_none}; playing library {instead.number} {instead.name} instead")
        return instead

    async def _still_gives_audio(self, channel: Channel, *, said: str) -> bool:
        """Whether the library ``channel`` gives audio NOW, asked through the guard; one line when it does not.

        For a station heard earlier in this run and about to be handed on: no walk along its shelf,
        because what is handed on is the station the house is on, or nothing. ``said`` opens the line.
        """
        verdict = await self.probe(channel.url, deadline_s=self.options.library_no_audio_s)
        if verdict is ProbeVerdict.AUDIO:
            return True
        station = f"library {channel.number} {channel.name}"
        self.log("zone", f"{said}: {station} gives no audio now ({verdict}); handing it nothing")
        return False

    async def _a_station_that_plays_instead(self, failed: LibraryPick, *, direction: int) -> tuple[Channel | None, int]:
        """The next station of ``failed``'s shelf that gives audio, and how many were asked on the way.

        In shelf order from the station that failed (``direction`` -1 against it), wrapping, and at most
        ``library.fallback_tries`` of them: an unbounded walk down a shelf of thousands, at
        ``library.no_audio_s`` each, would be a silent minute or more. A station met a second time
        ends the walk, which is how a shelf shorter than the tries is done with.
        """
        tried = {failed.station.id}
        after = failed.station.id
        for asked in range(self.options.library_fallback_tries):
            step = await self._shelf_step(failed, after=after, steps=direction)
            if step is None or step.station.id in tried:
                return None, asked
            tried.add(step.station.id)
            after = step.station.id
            channel = _channel_of(step)
            if channel is None:
                # Counted among the stations asked, so it is said like them: a silent skip would
                # leave "nor did N more" naming a station nobody can find in the log.
                self.log(
                    "dial", f"library {step.permanent} {step.station.name} has no address the house can play either"
                )
                continue
            verdict = await self.probe(channel.url, deadline_s=self.options.library_no_audio_s)
            if verdict is ProbeVerdict.AUDIO:
                return channel, asked + 1
            self.log("dial", f"library {step.permanent} {step.station.name} gives no audio ({verdict}) either")
        return None, self.options.library_fallback_tries

    async def _shelf_step(self, pick: LibraryPick, *, after: str, steps: int) -> LibraryPick | None:
        """The station ``steps`` from ``after`` on ``pick``'s shelf; None, and one line, when the store cannot say."""
        try:
            order = self.options.shelf_order
            return await self.store.shelf_step(pick.shelf, from_station=after, steps=steps, order=order)
        except StoreError as exc:
            self.log(ERROR_KIND, f"the shelf of library {pick.permanent} could not be read ({exc})")
            return None

    async def _resolve_the_remembered_library_number(self) -> None:
        """At a start, the station a remembered library number names now, heard the way a dial hears it.

        The number is what was remembered, not the station, so a restart is a fresh start: a short
        rank may name a different station than it did, and a fallback taken before is not kept. The
        station is asked for audio here, with the same walk along its shelf a dial takes, because
        nothing may play a library address this run has not heard (user, 2026-12-13): not the zone
        the first pass builds, and not a box switched out of multiroom, which is handed the same
        station. It is asked BEFORE the registry is read, so the first pass finds it decided; the
        cost is a start delayed by up to ``library.no_audio_s`` times one more than
        ``library.fallback_tries``, and only when stations give no audio. A stop meanwhile cancels
        the asking, which is a plain await on this task. When nothing answers, the house plays
        nothing for now, and the pass asks the same way again later, while a box is on
        (``ZoneReconcile._ask_the_remembered_number_again_soon``): a start after a power cut often
        comes before the uplink or the router's DNS answers.
        """
        number = self._channel
        if number is None or not reserved_for_the_library(number):
            return
        heard = await self._hear_the_remembered_number(number)
        self._now_on(number, heard=heard)

    async def _hear_the_remembered_number(self, number: str) -> Channel | None:
        """One asking of the remembered library ``number``: its station or the next of its shelf that gives audio.

        One line says what was found; when nothing was, it says when the next asking is due. The
        moment the asking ended is kept, because the next is due ``library.ask_again_s`` after it.
        """
        said = f"the remembered number {number}"
        otherwise = (
            "the house plays nothing for now; asking again while a box is on,"
            f" at most every {self.options.library_ask_again_s:g} s"
        )
        try:
            pick = await self._library_pick(number, why=said)
            if pick is None:
                self.log("dial", f"{said}: no library station found; {otherwise}")
                return None
            return await self._a_station_that_gives_audio(pick, said=said, otherwise=otherwise)
        finally:
            self._remembered_asked_at = time.monotonic()

    async def _library_pick(self, number: str, *, why: str) -> LibraryPick | None:
        """What the library says ``number`` names now; None, and one line, when it cannot say."""
        try:
            return await self.store.resolve_library(number, order=self.options.shelf_order)
        except StoreError as exc:
            self.log(ERROR_KIND, f"{why}: the library could not be read ({exc})")
            return None


def _channel_of(pick: LibraryPick) -> Channel | None:
    """The radio channel a library pick plays as, under its PERMANENT number; None for an unusable address.

    The permanent number is what "already playing" compares, so dialling a station by its short
    rank and then by its own number is the same channel. The address comes from somebody else's
    catalogue, so the channel's own refusal of an address the master cannot fetch is honoured here
    rather than raised into the dial.
    """
    try:
        return Channel(number=pick.permanent, name=pick.station.name, kind=ChannelKind.RADIO, url=pick.station.url)
    except ValueError:
        return None
