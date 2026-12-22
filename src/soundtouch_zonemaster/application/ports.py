"""Everything the two programs need from the world outside them, named as callables.

Most of these are a **callable Protocol** rather than a class with methods, because that is what
the old code actually reached for: ten module-level functions and three constructors. Naming each
one on its own keeps the substitution the same size as the thing being substituted - a test that
wants a different volume reader supplies a different function, not an object implementing every
method it does not care about. The ones that ARE objects - the house store, the service's view
of it and the switch that view hands out, one speaker's watch, MPD's control connection and the
two views of a master - are objects because that is what the adapter hands back.

They are bundled into two records, one per program, so a constructor takes ONE argument rather
than one per port, and so that a new port cannot be forgotten at a call site: adding a field to
:class:`ZoneServicePorts` breaks every place that builds one, which is the composition root and
the doubles in the tests, and nowhere else.

**Every type these mention is a domain or application type.** That is the whole point of the file:
``application`` may not import ``adapters``, so the service is handed functions whose SHAPES are
declared here and whose bodies live at the edge. It is also why the encryption a prototype run
asks for is the domain enum and not the protobuf value the wire carries - the mapping between them
belongs to the adapter that sends it.

The conformance check that each real adapter satisfies its port is in ``composition``, under
``TYPE_CHECKING``: this file cannot import the adapters to make it, and the composition root is
the one place that already names both sides.
"""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Protocol

if TYPE_CHECKING:
    import asyncio
    from collections.abc import AsyncGenerator, Mapping, Sequence
    from datetime import date, datetime
    from pathlib import Path

    from ..domain.alarm import Alarm, AlarmBook, AlarmDay
    from ..domain.browse import PageStatus, PlayAnswer, SearchHit, ShelfFilter, ShelfPage, ShelfSummary, SpeakerMode
    from ..domain.channellist import Channel, ChannelList
    from ..domain.enums import BoxKey, ChannelEnd, ChannelNotice
    from ..domain.events import SpeakerEvent
    from ..domain.favourites import Favourite, FavouriteRow
    from ..domain.housesettings import HouseSettings
    from ..domain.library import LibraryDeadlines, LibraryPick, LibraryReport, LibraryStatus, Shelf, ShelfOrder
    from ..domain.logfn import LogFn
    from ..domain.mpd import MpdStatus
    from ..domain.preferences import PreferenceName, PreferenceRow, PreferenceSource, PreferenceValue
    from ..domain.secret import Secret
    from ..domain.speakers import Speaker
    from ..domain.state import Place, ZoneState
    from ..domain.station import Station, StationRequest
    from ..domain.webaccess import AllowedSubnets, PageAddress
    from .options import ChannelPolicy, ChannelsExport, ChannelsText, Options, ServiceOptions

__all__ = [
    "PAGE_STOP_BOUND_S",
    "AddressOf",
    "AskNowPlaying",
    "ChannelNoticed",
    "FetchSpeakers",
    "HouseFace",
    "HouseStore",
    "IsAStop",
    "LibraryFetch",
    "LocationResolver",
    "MpdControlPort",
    "OpenHouseStore",
    "OpenLibraryFetch",
    "OpenLocationResolver",
    "OpenMpdControl",
    "OpenPageServer",
    "OpenProbe",
    "OpenPrototypeMaster",
    "OpenZoneMaster",
    "PageServer",
    "PressKey",
    "ProbeStation",
    "ProbeVerdict",
    "PrototypeMaster",
    "PrototypePorts",
    "ReadPreset",
    "ReadVolume",
    "RunService",
    "RunZone",
    "SelectStation",
    "ServiceCommands",
    "ServiceStore",
    "SetVolume",
    "SpeakerWatch",
    "StationSource",
    "StoreOffTheLoop",
    "SwitchReader",
    "WatchSpeaker",
    "ZoneMasterPort",
    "ZonePort",
    "ZoneServicePorts",
]


# --- the house database ---------------------------------------------------------------------------


class SwitchReader(Protocol):
    """The switch as the service uses it: read it now, or follow it for as long as we run.

    Both are awaited, because both read the database and the service reads nothing on its loop.
    """

    async def is_on(self) -> bool: ...

    def watch(self) -> AsyncGenerator[bool]: ...


class HouseStore(Protocol):
    """The house database: the state, the channel list, the switch, the preferences and the alarms,
    in one database - a SQLite file, or PostgreSQL.

    ``open`` comes first and ``close`` last. ``exclusive`` takes the one-writer lock: the service
    and a channel import take it, a switch flip, an export and a preference change do not. Every
    method refuses with ``StoreError`` while the store is not open.

    ``create=False`` refuses a SQLite file that is not there with ``StoreMissingError`` instead of
    creating it. Every caller but the service passes it - ``config`` and all the store verbs -
    because only the service creates the house database. A PostgreSQL server never creates a
    database on connect, so there it changes nothing.
    """

    where: str
    """The database, safe to print: the setting as given, or only its scheme when it carries a
    password. Set once the setting has been read, so it survives ``close()`` and a CLI that
    names the database in its human output does not need its own copy of the masking rule."""

    def open(self, *, exclusive: bool, create: bool = True) -> None: ...

    def close(self) -> None: ...

    def load_state(self) -> ZoneState: ...

    def save_state(self, state: ZoneState) -> None: ...

    def load_channels(self) -> ChannelList: ...

    def save_channels(self, channels: ChannelList) -> None: ...

    def export_channels(self, path: Path | None) -> ChannelsExport:
        """The list as its document; written atomically to ``path``, or nowhere when it is None."""
        ...

    def import_channels(self, source: ChannelsText) -> ChannelList:
        """Replace the list with a document's. Bytes and never a path, so nothing waits for a slow
        reader of a file or a pipe while the writer lock is held."""
        ...

    def is_on(self) -> bool: ...

    def set_switch(self, *, on: bool) -> bool: ...

    def load_preferences(self) -> tuple[PreferenceRow, ...]: ...

    def set_preference(
        self, name: PreferenceName, value: PreferenceValue, *, source: PreferenceSource
    ) -> PreferenceRow | None: ...

    def set_preferences(self, values: Mapping[PreferenceName, PreferenceValue], *, source: PreferenceSource) -> None:
        """Every one of ``values``, in ONE transaction: all of them are stored, or none is.

        For values decided together - a calibration's window and hold - which are one decision a
        person made once. Stored one call each, a refusal of the second would leave the first
        behind, and the house would run on half a calibration that nobody made.
        """
        ...

    def unset_preference(self, name: PreferenceName) -> PreferenceRow | None: ...

    def load_alarm_book(self, *, since: date) -> AlarmBook: ...

    def save_alarm(self, alarm: Alarm) -> None: ...

    def remove_alarm(self, name: str) -> bool: ...

    def save_alarm_day(self, day: AlarmDay) -> None: ...

    def set_alarm_pause(self, through: date | None) -> None: ...

    def replace_library(
        self, archive: Path, *, sha: str, order: ShelfOrder, max_bad_fraction: float, max_unpacked_bytes: int
    ) -> LibraryReport:
        """Replace the station library with ``archive``'s in ONE transaction and give the new numbers.

        Needs the store opened exclusive. A refusal (an archive that is no library or unpacks to
        more than ``max_unpacked_bytes``, more than ``max_bad_fraction`` bad lines) is a
        ``StoreError``, and the house keeps the library it had.
        """
        ...

    def library_status(self) -> LibraryStatus | None: ...

    def resolve_library(self, number: str, *, order: ShelfOrder) -> LibraryPick | None: ...

    def shelf_step(
        self, shelf: Shelf, *, from_station: str | None, steps: int, order: ShelfOrder
    ) -> LibraryPick | None: ...

    def shelf_candidates(
        self, shelf: Shelf, *, after: int, limit: int, order: ShelfOrder
    ) -> tuple[LibraryPick, ...]: ...

    def favourites(self) -> tuple[FavouriteRow, ...]:
        """Every favourite in the order starred, each under its permanent number on its shelf."""
        ...

    def add_favourite(self, favourite: Favourite, *, now: datetime) -> None:
        """Star ``favourite``; nothing when it is starred already.

        Refused with ``FavouriteRefusedError`` (a ``ValueError``, never a ``StoreError``) when the
        house holds ``MAX_FAVOURITES`` already or the station has no permanent number on that shelf.
        """
        ...

    def remove_favourite(self, favourite: Favourite) -> None:
        """Unstar ``favourite``; nothing when it was not starred."""
        ...

    def library_shelves(self, *, order: ShelfOrder) -> tuple[ShelfSummary, ...]:
        """Every named style shelf, then every country shelf a station stands on, each with its active station count."""
        ...

    def countries_without_a_shelf(self, *, order: ShelfOrder) -> int:
        """How many countries have a number and no station standing on their shelf, so no shelf above."""
        ...

    def shelf_page(
        self, shelf: Shelf, *, only: ShelfFilter, after: int, limit: int, order: ShelfOrder
    ) -> ShelfPage | None:
        """One page of ``shelf``, narrowed by ``only``; None for a shelf with no name or number.

        A filter that means nothing on that shelf (a style on a style shelf) is refused with ``ValueError``.
        """
        ...

    def search_library(self, folded: str, *, limit: int, order: ShelfOrder) -> tuple[SearchHit, ...]:
        """At most ``limit`` active numbered stations whose folded name holds ``folded``, best-voted first."""
        ...


class OpenHouseStore(Protocol):
    """A store over one database, not yet opened. Opening it is the first thing that touches it.

    ``password`` has no default on purpose: every caller that names a database must also say
    whether it has a password for it, so a new path to the store cannot forget it silently.
    ``None`` passes nothing, and the driver finds its own (``~/.pgpass`` for PostgreSQL)."""

    def __call__(self, database: str, *, password: Secret | None, log: LogFn) -> HouseStore: ...


class ServiceStore(Protocol):
    """The house database as the SERVICE reaches it: every call awaited, and none run on its loop.

    The loop that holds the house also times the zone - the clock on UDP 40005 and the frames on
    TCP 40003 and 40030 are answered from it - so a store call made there takes its time out of the audio.
    Measured 2026-09-29: a state save on PostgreSQL took up to 10.75 ms, and one on SQLite, whose
    ``synchronous = FULL`` is deliberate, stalled for 20 to 24 ms, which is most of a frame period.

    Only what the service calls is here; the CLI's verbs are one-shot processes with no zone to
    time and keep the plain :class:`HouseStore`. ``where`` is that store's, unchanged.

    **Every write is queued when it is CALLED, not when it is awaited** (the methods that are not
    ``async def``: the saves, the switch, the preferences, the library, the favourites), in call order,
    and each runs after everything queued before it. That is what lets a caller that may not wait -
    the reader, which a person's key press reaches - still have its save written in its place: it
    asks and goes on, and the next save cannot overtake it. A write once asked for stays queued even
    when whoever awaits it is cancelled, and ``close`` runs after every write asked for before it;
    a stop whose close finishes therefore loses nothing the house ASKED for before it. Decided is
    not asked: a caller that decides several writes together asks for all of them before it awaits
    any, because a stop cancels it at its first await and a write not yet called is never queued.
    A failed write raises where it is awaited, as :class:`~soundtouch_zonemaster.application.errors.StoreError`,
    like the store's own, and never where it is called - a store that is not open included - so the
    reader cannot have one thrown into it. A write that fails after its awaiter was cancelled is said by the store
    itself, because nobody else is left to say it.

    **Waiting on it is bounded where the speakers wait.** ``close`` gives up on calls that do not
    come back within its own bound, says so, and returns: a database host that vanished can hold a
    call for minutes where nothing reaches it, and the stop has a zone to dissolve. The calls it
    gave up on stay queued, and they and the close run only if the call holding them up ends before
    the process exits; if it does not, they are lost with the process, and the close says how many
    writes that is.
    """

    where: str

    async def open(self, *, exclusive: bool) -> None: ...

    async def close(self) -> None: ...

    async def load_state(self) -> ZoneState: ...

    def save_state(self, state: ZoneState) -> Awaitable[None]: ...

    async def load_channels(self) -> ChannelList: ...

    def save_channels(self, channels: ChannelList) -> Awaitable[None]: ...

    async def load_preferences(self) -> tuple[PreferenceRow, ...]: ...

    def set_preferences(
        self, values: Mapping[PreferenceName, PreferenceValue], *, source: PreferenceSource
    ) -> Awaitable[None]:
        """:meth:`HouseStore.set_preferences`, queued like the other writes: all or none."""
        ...

    def unset_preference(self, name: PreferenceName) -> Awaitable[PreferenceRow | None]:
        """:meth:`HouseStore.unset_preference`, queued like the other writes: the row it removed."""
        ...

    def set_switch(self, *, on: bool) -> Awaitable[bool]:
        """:meth:`HouseStore.set_switch`, queued like the other writes; its answer says whether the switch moved.

        Only the row: the service acts on it when its watch (:class:`SwitchReader`) next reads it.
        """
        ...

    async def load_alarm_book(self, *, since: date) -> AlarmBook: ...

    def save_alarm_day(self, day: AlarmDay) -> Awaitable[None]:
        """:meth:`HouseStore.save_alarm_day`, queued when it is called like the other writes."""
        ...

    def switch(self, *, poll_s: float) -> SwitchReader: ...

    def replace_library(
        self, archive: Path, *, sha: str, order: ShelfOrder, max_bad_fraction: float, max_unpacked_bytes: int
    ) -> Awaitable[LibraryReport]:
        """:meth:`HouseStore.replace_library`, queued when it is called like the other writes.

        Every store call queued behind it waits for it, about a second for the whole library, so a
        dial in that second waits as long.
        """
        ...

    async def library_status(self) -> LibraryStatus | None: ...

    async def resolve_library(self, number: str, *, order: ShelfOrder) -> LibraryPick | None: ...

    async def shelf_step(
        self, shelf: Shelf, *, from_station: str | None, steps: int, order: ShelfOrder
    ) -> LibraryPick | None: ...

    async def shelf_candidates(
        self, shelf: Shelf, *, after: int, limit: int, order: ShelfOrder
    ) -> tuple[LibraryPick, ...]: ...

    async def favourites(self) -> tuple[FavouriteRow, ...]: ...

    def add_favourite(self, favourite: Favourite, *, now: datetime) -> Awaitable[None]: ...

    def remove_favourite(self, favourite: Favourite) -> Awaitable[None]: ...

    async def library_shelves(self, *, order: ShelfOrder) -> tuple[ShelfSummary, ...]: ...

    async def shelf_page(
        self, shelf: Shelf, *, only: ShelfFilter, after: int, limit: int, order: ShelfOrder
    ) -> ShelfPage | None: ...

    async def search_library(self, folded: str, *, limit: int, order: ShelfOrder) -> tuple[SearchHit, ...]: ...


class StoreOffTheLoop(Protocol):
    """Take a store the service has built and not opened, and hand back the one it calls instead.

    A port rather than something the service does itself, because the mechanism is a thread and
    threads are the edge's business: ``application`` decides THAT the store is kept off its loop,
    and the adapter decides how. It is a port of its own rather than folded into ``open_store``,
    so the store the service is handed stays one a test can wrap at that seam, while what runs it
    is still the production answer.
    """

    def __call__(self, store: HouseStore, /, *, log: LogFn) -> ServiceStore: ...


# --- the speakers, and the service next door --------------------------------------------------


class FetchSpeakers(Protocol):
    """Who the speakers are, from AfterTouch's own device list.

    Raises ``RegistryError`` when the read fails or when NO entry in the list is usable. A list
    with some usable entries yields those, and ``log`` names each one dropped - a half-discovered
    device is normal in a discovery result and must not cost the house the speakers beside it.
    """

    def __call__(self, base_url: str = ..., *, log: LogFn | None = ...) -> Awaitable[tuple[Speaker, ...]]: ...


IsAStop = Callable[[BaseException], bool]
"""Whether an exception is the service being stopped, rather than something that failed.

The service's signal handlers raise the stop into whatever frame runs when the signal lands, so it
can arrive inside a block that keeps the house running through any failure (the page's task). That
block asks this first and lets the stop go on; what a stop looks like belongs to the adapter that
installs the handlers, which ``application`` may not name."""

AddressOf = Callable[[str], "Awaitable[str | None]"]
"""Where a box is right now, or ``None`` while the registry does not list it.

Asked again on every reconnect rather than captured once, which is how an observer follows a box
that moved to a new lease without anybody restarting anything.
"""


ChannelNoticed = Callable[[str, "ChannelNotice"], None]
"""Told of a box's notification channel as it opens and as it is lost, in order with its frames."""


class SpeakerWatch(Protocol):
    """One box's notification channel, held open and reconnected for as long as it runs."""

    async def run(self, noticed: ChannelNoticed) -> None: ...


class WatchSpeaker(Protocol):
    """Start watching one box. The service holds the returned object's ``run`` as a task."""

    def __call__(
        self,
        device_id: str,
        /,
        *,
        address_of: AddressOf,
        events: asyncio.Queue[SpeakerEvent],
        log: LogFn,
        policy: ChannelPolicy,
    ) -> SpeakerWatch: ...


class ReadVolume(Protocol):
    """One box's volume, as a number between 0 and 100."""

    def __call__(self, ip: str, /) -> Awaitable[int]: ...


class SetVolume(Protocol):
    """Put one box at one level."""

    def __call__(self, ip: str, level: int, /) -> Awaitable[None]: ...


class PressKey(Protocol):
    """Tap one key on one box, a press and a release, the way a person's finger does."""

    def __call__(self, ip: str, key: BoxKey, /) -> Awaitable[None]: ...


class SelectStation(Protocol):
    """Start one station on one box, without a zone and without a master stream."""

    def __call__(self, ip: str, /, *, url: str, name: str) -> Awaitable[None]: ...


class AskNowPlaying(Protocol):
    """What one box says it is playing, or ``None`` when it did not answer."""

    def __call__(self, ip: str, device_id: str, /) -> Awaitable[SpeakerEvent | None]: ...


class ReadPreset(Protocol):
    """What sits on one of a box's six preset keys. Raises when the key is not set."""

    def __call__(self, ip: str, number: int, /) -> Awaitable[StationRequest]: ...


# --- the daemon that holds the house's own music ------------------------------------------------


class MpdControlPort(Protocol):
    """MPD as the SERVICE drives it: put this playlist on, and move about inside it.

    Fewer methods than the client's whole verb list, because a port is what the caller needs and
    not what the adapter can do. Reading a position back arrives here when something reads it.
    """

    async def play_entry(self, entry: str, *, place: Place | None = ..., end: ChannelEnd) -> None:
        """Load one stored playlist and play it, from the start or from where the house left it.

        A place is a track and an offset together, because neither half is a place on its own.
        ``end`` decides what MPD does when the queue runs out by itself, and it is said on every
        load because MPD holds one such setting for the whole daemon.

        Raises :class:`~soundtouch_zonemaster.application.errors.NotInMpdError` when the
        channel names a playlist MPD does not have, which is a mistake in the channel file rather
        than a fault; any other refusal and every way the daemon can be unreachable arrive as
        :class:`~soundtouch_zonemaster.application.errors.MpdError` or an ``OSError``.
        """

    async def play_files(self, files: Sequence[str], *, place: Place | None = ..., end: ChannelEnd) -> None:
        """Build the queue from these files in THIS order, and play it from the start or a place.

        The order is the caller's, because it is the domain's rule and not MPD's database order. No
        files empties the queue and plays nothing. It fails the way :meth:`play_entry` does.
        """

    async def files_under(self, directory: str) -> tuple[str, ...]:
        """Every file MPD can play under that directory, subdirectories included, in MPD's order.

        Raises :class:`~soundtouch_zonemaster.application.errors.NotInMpdError` for a directory MPD
        does not have, which is a mistake in the channel file rather than a fault.
        """
        ...

    async def queue_files(self) -> tuple[str, ...]:
        """The path of every entry in the queue, in queue order: what a held key steps by."""
        ...

    async def play_at(self, position: int) -> None:
        """Play one entry of the queue, counting from zero, which is where a press lands.

        The caller names the entry rather than asking for the next one, because a press past
        either end wraps on every channel and MPD's own ``next`` stops there when ``repeat`` is
        off. It fails the way :meth:`play_entry` does.
        """

    async def pause(self) -> None:
        """Hold MPD where it is, for the page's Stop. It fails the way :meth:`play_entry` does."""

    async def resume_at(self, place: Place | None) -> None:
        """Play on from ``place`` in the queue MPD holds, or from where it stands for None.

        The end of a pause, on the channel the pause held: the queue is the one MPD was given, so
        the place's index is still good. It fails the way :meth:`play_entry` does.
        """

    async def status(self) -> MpdStatus:
        """What MPD is doing, with every key a stopped one omits left as ``None`` rather than 0.

        It is asked two things: how far into the current entry MPD has got, before the house
        leaves the channel, and where in the queue it is, before a press moves it. The record is a
        domain one, so both sides of this port may name it.
        """
        ...

    async def close(self) -> None:
        """Drop the connection.

        Here because the service needs it, not because the adapter has it: a connection that has
        failed once goes on failing, so the caller throws it away and opens a fresh one at the
        next channel change rather than reporting a dead socket for the rest of the day.
        """


# --- the station library's data repo ---------------------------------------------------------------


class LibraryFetch(Protocol):
    """The data repo the station library comes from. Every failure is a ``LibraryFetchError``."""

    async def latest(self) -> str:
        """The commit sha the data repo's default branch points at now."""
        ...

    async def download(self, sha: str, dest: Path) -> int:
        """The archive of commit ``sha`` written to ``dest``; the bytes written.

        Refuses an archive larger than the cap it was opened with, and leaves no ``dest`` behind
        on any failure, a stop included.
        """
        ...


class OpenLibraryFetch(Protocol):
    """Open the data repo ``repo`` (``owner/name``), refusing an archive over ``cap_bytes``.

    Each ask is given up at its deadline in ``deadlines``. It takes no log: a library reports
    through what it raises, and the worker that asked writes the line.
    """

    def __call__(self, repo: str, *, cap_bytes: int, deadlines: LibraryDeadlines) -> LibraryFetch: ...


class ProbeVerdict(StrEnum):
    """What asking a library station for audio found, before the zone was switched to it.

    Only ``AUDIO`` plays; every other word is a reason the house tries the next candidate instead.
    """

    AUDIO = "audio"
    """A confirmed MP3 or ADTS frame arrived inside the deadline."""
    NO_AUDIO = "no_audio"
    """The station answered, but what it sent held no frame: a web page, noise, or a stream that ended."""
    TIMEOUT = "timeout"
    """No frame by the deadline: the station stalled, or is too slow to start."""
    HLS = "hls"
    """An HLS playlist, which the house does not play."""
    REFUSED = "refused"
    """The guard refused an address on the way: a private or local host, a bad port, a bad name."""
    UNREACHABLE = "unreachable"
    """No answer that is a stream: the connection failed, or the station answered an error."""


class ProbeStation(Protocol):
    """Ask a library station whether it gives audio now, within ``deadline_s``. Never raises."""

    async def __call__(self, url: str, *, deadline_s: float) -> ProbeVerdict: ...


class OpenProbe(Protocol):
    """Build the probe the service asks every library station through, once, with its narration."""

    def __call__(self, *, log: LogFn) -> ProbeStation: ...


class OpenMpdControl(Protocol):
    """Open a control connection to MPD.

    Built on the FIRST MPD channel the house plays and then kept, rather than in the constructor:
    a house with nothing but radio channels never opens one, and a service that connected at start
    would report a daemon it does not need as a fault.
    """

    def __call__(self, host: str, port: int, log: LogFn) -> MpdControlPort: ...


# --- the zone itself ----------------------------------------------------------------------------


class LocationResolver(Protocol):
    """Completes a relative Orion location the way a speaker does, for the fetch and a speaker apart.

    AfterTouch stores a preset as ``/station?data=...`` and leaves the base to the speaker's own
    service registry. The two callers want different things from it. The master's own fetch needs
    SOME absolute url before it can send a byte, so it waits for the registry and takes the
    fallback when there is none (:meth:`absolute`). A document handed to a SPEAKER - every
    ``/select``, the item the zone shows its slaves, anything a box may store - must never be
    completed against a guess, because a box keeps what it stores, and it must never wait on a
    neighbour, because it is built on a person's press (:meth:`for_a_speaker`). The channel list
    keeps the location as it was stored. One per service, shared with the master's sources, so
    both are completed against the same base.
    """

    async def absolute(self, location: str) -> str:
        """``location`` naming the station completely, for the master's own fetch; waits for the registry."""
        ...

    def for_a_speaker(self, location: str) -> str:
        """``location`` as a speaker may be handed it, at once: absolute only against a base the registry named.

        When no such base is known yet the location comes back as stored, for the speaker to
        complete through its own registry (proven for a stored preset; not yet measured for a
        ``/select``), and a read starts in the background, so a later document can be absolute.
        Never waits, and never uses the fallback.
        """
        ...

    def warm(self) -> None:
        """Start reading the registry now, in the background, so the first document a speaker is shown can be absolute.

        Called once when the service starts, long before the first station: a person switching a
        box on is seconds or hours away, and the read takes milliseconds. Never waits; a read
        already running, a base already named, or a registry left alone after it could not be
        read, starts nothing more.
        """
        ...

    def forget(self, url: str) -> None:
        """A fetch of ``url`` failed before a byte came back, so the base it was completed against is suspect."""
        ...

    async def close(self) -> None:
        """End a background registry read still in flight; the end of a run must not wait it out."""
        ...


class OpenLocationResolver(Protocol):
    """Build the one resolver a service run holds, against the service named by ``[registry] url``."""

    def __call__(self, service_url: str, /, *, log: LogFn) -> LocationResolver: ...


class ZoneMasterPort(Protocol):
    """The master as the SERVICE drives it: lifecycle, membership, and the station.

    ``slaves`` is read for one question only - is the zone empty - so it is a read-only mapping
    of whatever the adapter keeps per member, and this file deliberately does not name that type.
    """

    station: Station | None

    @property
    def slaves(self) -> Mapping[str, object]: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def play(self, request: StationRequest) -> Station | None: ...

    async def stop_station(self) -> None: ...

    async def add_slave(self, ip: str) -> None: ...

    async def slave_left(self, ip: str) -> None: ...

    async def release(self, ip: str) -> None: ...

    async def dissolve(self) -> None: ...

    def slaves_left_on_an_old_stream(self) -> list[str]: ...

    async def put_back_on_the_station(self, peer: str) -> bool: ...


class OpenZoneMaster(Protocol):
    """Build the master the service holds. Not started here: the service starts it under its lock.

    Seven parameters because a constructor's parameter list is what this mirrors: the port exists so
    a type checker can compare the two, and a shorter one would stop describing the thing. Bundling
    them into a record would move the same seven one call further out and change the service body,
    which is the one thing this milestone's split may not do.
    """

    def __call__(  # noqa: PLR0913 - see above: this signature IS ZoneMaster's, mirrored
        self,
        *,
        bind_ip: str,
        device_id: str,
        log: LogFn,
        events: asyncio.Queue[SpeakerEvent],
        slave_heard: Callable[[str], None],
        ignore_selects: bool,
        locations: LocationResolver,
    ) -> ZoneMasterPort: ...


class ZonePort(Protocol):
    """What the prototype's run loop needs from the master it is holding.

    Named for the same reason ``http_api.MasterPort`` is: these three are the whole orchestration
    of a run, and without a seam the only way to reach them was to replace the function that calls
    them, which tests what the stand-in does rather than what the code does.
    """

    station: Station | None

    async def add_slave(self, ip: str) -> None: ...

    async def play(self, request: StationRequest) -> Station | None:
        """None when a newer select overtook this one. The run loop starts stations one at a time,
        so it never sees that; a preset press on a slave can, which is why the return says so."""


class PrototypeMaster(ZonePort, Protocol):
    """What one whole prototype run needs: the run loop's three, and the lifecycle around them."""

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def dissolve(self) -> None: ...


class OpenPrototypeMaster(Protocol):
    """Build the master one run holds, from the option set that run was given.

    The whole record rather than one keyword per field it reads: the master takes five of them,
    and naming each here would only move the same list one call further out.
    """

    def __call__(self, options: Options, /, *, log: LogFn) -> PrototypeMaster: ...


StationSource = Callable[[str, int], "Awaitable[StationRequest]"]
"""A station off a speaker's preset key, which is where the prototype gets something to play."""


# --- the house's web page -------------------------------------------------------------------------


class HouseFace(Protocol):
    """What the web page may ask of the house: reads, its own favourites, and what a person hears.

    How many rows an answer holds is the house's choice (``PAGE_ROWS``, ``SEARCH_ROWS``), never the
    caller's. ``shelf_page``'s ``after`` reaches the store as given, so the caller bounds it to
    0..``MAX_AFTER`` first, as it does the length of a search.
    """

    async def page_status(self) -> PageStatus: ...
    async def shelves(self) -> tuple[ShelfSummary, ...]: ...
    async def shelf_page(self, shelf: Shelf, *, only: ShelfFilter, after: int) -> ShelfPage | None: ...
    async def search(self, folded: str) -> tuple[SearchHit, ...]: ...
    def house_channels(self) -> tuple[Channel, ...]: ...
    async def favourites(self) -> tuple[FavouriteRow, ...]: ...
    async def add_favourite(self, favourite: Favourite) -> None: ...
    async def remove_favourite(self, favourite: Favourite) -> None: ...

    async def play(self, number: str, *, asked_by: str) -> PlayAnswer | None:
        """Put the house on ``number``, switching it on when it is off; None when nothing has that number.

        ``asked_by`` is the browser's address, for the log, as for every request below that takes it.
        The answer comes once the number is booked, or after a bound as ``still_asking`` while the
        asking goes on. A caller that stops waiting ends nothing. Raises ``DialsBusyError`` when
        too many plays and steps are under way, ``DialsStoppedError`` when the service stops first.
        """
        ...

    async def step(self, steps: int, *, asked_by: str) -> PlayAnswer:
        """Next (``1``) or previous (``-1``), as a speaker's step keys mean it where the house is now.

        It never switches the house on, and it shares ``play``'s bounds and refusals.
        """
        ...

    async def pause(self, *, asked_by: str) -> bool:
        """The page's Stop: every speaker in multiroom muted, MPD paused; whether anybody heard the house.

        A play, a step or a number dialled at a speaker ends the pause. It also ends every play and
        step of the page asked for before it. The house's switch is not touched.
        """
        ...

    async def all_off(self, *, asked_by: str) -> bool:
        """The page's power button: every speaker in multiroom to standby; whether there was one.

        A speaker playing on its own is left alone, and the house's switch is not touched. It ends
        every play and step of the page asked for before it, as a pause does.
        """
        ...

    def turn(self, step: int, *, asked_by: str) -> bool:
        """Move every speaker in multiroom by ``step`` from its own level; False when none is in it.

        Not a coroutine: it only queues the writes, so no request ever waits on a speaker.
        """
        ...

    async def speaker_power(self, device_id: str, *, on: bool, asked_by: str) -> bool:
        """Switch one speaker on or off; whether that changed anything.

        ``asked_by`` is the browser's address, for the log. Raises ``SpeakerRefusedError`` for a
        speaker the house does not know, a protected one, or one that has named no source yet.
        """
        ...

    async def speaker_mode(self, device_id: str, *, mode: SpeakerMode, asked_by: str) -> bool:
        """Put one speaker in multiroom or on its own; whether that changed anything. Refused as above."""
        ...

    def speaker_turn(self, device_id: str, step: int, *, asked_by: str) -> None:
        """Move one speaker by ``step``; refused as above, and as off while it is in standby.

        ``asked_by`` is the browser's address, for the log, as for the other two."""
        ...

    def settings(self) -> HouseSettings:
        """Every preference as the house runs on it, and the consoles it knows."""
        ...

    async def set_setting(self, name: PreferenceName, value: object, *, asked_by: str) -> HouseSettings:
        """Store ``value`` for one preference and run on it at once; the settings as they are then.

        Raises ``PreferenceRefusedError``, before anything is stored, for a value it cannot hold.
        """
        ...

    async def reset_setting(self, name: PreferenceName, *, asked_by: str) -> HouseSettings:
        """Let the configuration decide one preference again; the settings as they are then."""
        ...


PAGE_STOP_BOUND_S: Final = 3.0
"""How long a cancelled ``PageServer.serve`` may take to return: graceful shutdown gets 2 s of it.

Part of the port's contract rather than the adapter's, because the service waits on it: it lets
the page go after the stand-down, and never waits longer than this for it."""


class PageServer(Protocol):
    """The page, served until cancelled; a server that cannot listen raises PageServerError.

    The server names its address in the log once it listens, and never before: a line written
    ahead of the bind would announce a page on a port that turns out to be taken.

    A cancelled ``serve`` returns within ``PAGE_STOP_BOUND_S``. A service stop (``IsAStop``) raised
    into one of its requests ends ``serve`` with that stop, within the same bound.
    """

    async def serve(self) -> None: ...


class OpenPageServer(Protocol):
    """Build the page server for one run: where it listens and by what names, who may open it, what it asks."""

    def __call__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer: ...


# --- what a command runs ------------------------------------------------------------------------


RunService = Callable[["ServiceOptions"], "Coroutine[Any, Any, int]"]
"""Hold the house until stopped. The seam the service command's tests substitute. A coroutine
rather than any awaitable, because the command hands it to ``asyncio.run``, which typeshed types
as taking a coroutine."""

RunZone = Callable[["Options"], "Coroutine[Any, Any, int]"]
"""One whole run of the prototype. The seam the run-loop tests substitute. A coroutine for the
same reason as :data:`RunService`."""


# --- the two bundles ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class ZoneServicePorts:
    """Everything the service reaches the world through, in one argument.

    Every field required and none defaulted, on purpose: a port that defaulted to the real adapter
    would make ``application`` import it, and a port that defaulted to a no-op would let a test
    pass while the thing it meant to exercise was never called.
    """

    open_store: OpenHouseStore
    off_the_loop: StoreOffTheLoop
    fetch_speakers: FetchSpeakers
    watch_speaker: WatchSpeaker
    open_zone_master: OpenZoneMaster
    open_locations: OpenLocationResolver
    read_volume: ReadVolume
    set_volume: SetVolume
    select_station: SelectStation
    press_key: PressKey
    ask_now_playing: AskNowPlaying
    read_preset: ReadPreset
    open_mpd: OpenMpdControl
    open_library_fetch: OpenLibraryFetch
    open_probe: OpenProbe
    open_page_server: OpenPageServer
    is_a_stop: IsAStop


@dataclass(frozen=True, slots=True, kw_only=True)
class PrototypePorts:
    """The two the prototype needs: something to hold, and something to play on it."""

    open_master: OpenPrototypeMaster
    station_source: StationSource


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceCommands:
    """What the service's CLI group is handed: the run, and the opener its store verbs use.

    The verbs cannot import the file adapter (the adapter families are independent), so the
    opener arrives the way the run does.
    """

    run: RunService
    open_store: OpenHouseStore
