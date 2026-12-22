"""What one running service is: every field it holds, and the store it writes them to.

The bottom of the chain. ``ZoneService`` was one class of sixty-one methods, and it is eleven
classes now, each extending the one before it - so this is where the constructor lives, together
with the one helper it calls, because between them they create every field the ten above read.

The chain's rule is that a method may call only methods of its own class or of an earlier one, so
reading it from here upwards is reading it in dependency order: the state, the channel list, the
station library, the speakers, the volumes, the zone, the preferences, the dialling, the keys, the
page, and the run that starts them.

The one thing here that is not a field is the saved STATE, which is written from a single place
on purpose: membership changes and a dialled channel both land in it, and a writer per caller
would have lost every channel somebody dialled without the zone also changing. It is written OFF
the event loop, like every call into the house database (``ServiceStore``): awaited where the
caller may wait, and queued where it may not.
"""

import asyncio
import math
import time
from typing import TYPE_CHECKING

from ...domain.calibration import Calibration, Gesture
from ...domain.channellist import ChannelList, reserved_for_the_library
from ...domain.dialling import Dialler
from ...domain.housevolume import HouseVolume
from ...domain.logfn import ERROR_KIND
from ...domain.longpress import LongPresses
from ...domain.membership import Membership
from ...domain.presses import Presses
from ...domain.state import Place, ZoneState
from .mpdlock import MpdLock

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ...domain.channellist import Channel
    from ...domain.events import SpeakerEvent
    from ...domain.logfn import LogFn
    from ...domain.preferences import PreferenceName, PreferenceRow
    from ...domain.speakers import Speaker
    from ..options import ServiceOptions
    from ..ports import MpdControlPort, ZoneMasterPort, ZoneServicePorts

__all__ = ["LastReported", "OwedEcho", "OwedEchoes", "PageWait", "ServiceState"]


class PageWait:
    """One play or step of the web page that has not begun to be booked, so that its task may be ended.

    ``number`` and ``name`` are what it asks for as far as it is known: a step learns where it
    leads, and a library number its station, only on the way.
    """

    __slots__ = ("ended", "name", "number", "task")

    def __init__(self, task: asyncio.Task[object], *, number: str, name: str | None) -> None:
        self.task = task
        self.number = number
        self.name = name
        self.ended = False
        """Set by whoever cancels the task because of a later wish or an Off; a service's stop does not."""


class OwedEcho:
    """One command of ours, waiting for the single frame the box will answer it with.

    A volume write is owed one touch; a ``/select`` is owed one touch AND one selection, held in
    two books because the two frames arrive in either order (measured 2026-09-24).
    """

    __slots__ = ("until",)

    def __init__(self) -> None:
        self.until = math.inf
        """Epoch seconds, the clock ``received_at`` is on. Infinite while the command is in flight."""


class OwedEchoes:
    """Every command of ours a box has not answered yet, per kind of frame and per box.

    Two books, because a ``/select`` is owed a selection AND a touch and the two arrive in either
    order (measured 2026-09-24), while a volume write is owed the touch alone. Held as one field
    because every caller that owes one kind has to be read against the other.
    """

    __slots__ = ("_selections", "_touches")

    def __init__(self) -> None:
        self._touches: dict[str, list[OwedEcho]] = {}
        self._selections: dict[str, list[OwedEcho]] = {}

    def owe_touch(self, device_id: str) -> OwedEcho:
        """Owe this box's next ``userActivityUpdate`` to a command about to be sent."""
        return _owe(self._touches, device_id)

    def owe_selection(self, device_id: str) -> OwedEcho:
        """Owe this box's next ``nowSelectionUpdated`` to a ``/select`` about to be sent."""
        return _owe(self._selections, device_id)

    def claim_touch(self, device_id: str, *, at: float) -> bool:
        """Whether a touch this box reported at ``at`` is one a command of ours is owed."""
        return _claim_one(self._touches, device_id, at=at)

    def claim_selection(self, device_id: str, *, at: float) -> bool:
        """Whether a selection this box reported at ``at`` is one a ``/select`` of ours is owed."""
        return _claim_one(self._selections, device_id, at=at)


def _owe(book: dict[str, list[OwedEcho]], device_id: str) -> OwedEcho:
    owed = OwedEcho()
    book.setdefault(device_id, []).append(owed)
    return owed


def _claim_one(book: dict[str, list[OwedEcho]], device_id: str, *, at: float) -> bool:
    """Hand ONE owed echo over to a frame this box sent at ``at``, if any is still owed.

    One frame per command and no more, which is what keeps a person pressing in the middle of our
    own traffic from being swallowed with it. Entries whose window has passed are dropped here, so
    a command whose echo never came stops claiming anything once it expires.
    """
    owed = [echo for echo in book.get(device_id, []) if at <= echo.until]
    if not owed:
        book.pop(device_id, None)
        return False
    book[device_id] = owed[1:]
    return True


class LastReported:
    """The conditions that are said when they CHANGE, each as the last pass or poll found it.

    Each one persists across many passes - a busy port, a number being dialled, a placeholder in
    the device list - and a line per pass was the same sentence several times a second.
    """

    __slots__ = ("ports_busy", "skipped_in_registry", "waiting_on_a_number")

    def __init__(self) -> None:
        self.ports_busy = False
        """Whether a listening port was held by something else. It also paces the next pass."""
        self.waiting_on_a_number: frozenset[str] = frozenset()
        """The boxes left out because a number was still open."""
        self.skipped_in_registry: frozenset[str] = frozenset()
        """The device-list entries the read had to skip."""


class ServiceState:
    """One service's whole state, and the one writer of the record a restart starts from."""

    def __init__(
        self, options: ServiceOptions, *, log: LogFn, ports: ZoneServicePorts, idle_minute_s: float = 60.0
    ) -> None:
        self.options = options
        self.log = log
        self.ports = ports
        """Everything outside this program: the house database, the speakers, the service next door.

        One record rather than one argument per port, and with no defaults, so that adding a
        port breaks every place that builds one - which is the composition root and the tests."""
        self._no_zone_held_yet(options)
        self._no_library_station_yet(ports, log=log)
        self.events: asyncio.Queue[SpeakerEvent] = asyncio.Queue()
        """The one stream: the observers put frames on it, the master's HTTP face puts keys."""
        self._positions: dict[str, Place] = {}
        """Where each MPD channel was left, by channel number, as the saved state remembers it.

        Written when the house LEAVES a channel rather than while it plays one: MPD keeps no
        position per stored playlist, and asking it every second would be a file write per second
        for a number nothing reads until the next time somebody dials that channel."""
        self._mpd_channel: str | None = None
        """The channel number MPD is currently holding, or nothing while it holds none.

        It cannot be derived from what the ZONE is playing, because a dialled number sets that
        before anything is asked of MPD - so by the time the position of the channel being LEFT is
        wanted, the other answer already names the new one."""
        self._mpd: MpdControlPort | None = None
        """The control connection to MPD, opened on the first MPD channel and never before.

        A house with nothing but radio channels never opens one, which is what keeps MPD an
        optional part of the machine rather than something the service checks for at startup.
        It is not closed on a stand-down: the switch going off ends the ZONE, and MPD holding a
        socket open costs nothing, while reconnecting per channel change would cost a round trip
        in front of the one exchange whose ORDER the house can hear."""
        self.store = ports.off_the_loop(
            ports.open_store(options.database, password=options.database_password, log=log), log=log
        )
        """The house database. Opened by ``run`` before anything is taken from the house, closed last.

        Built here and not opened, so constructing a service touches no disk and starts no thread;
        the switch below is handed out now because it reads through the store only when it is
        asked. Every call into it runs off this loop, which also times the zone."""
        self.switch = self.store.switch(poll_s=options.switch_poll_s)
        self._library = ports.open_library_fetch(
            options.library_repo, cap_bytes=options.library_cap_bytes, deadlines=options.library_deadlines
        )
        """The data repo the station library comes from. Built here, asked nothing until the library
        worker runs: constructing a service reaches no network."""
        self.policy = Membership(
            master_device_id=options.device_id,
            now=time.time,
            unreachable_timeout_s=options.unreachable_timeout_s,
            consoles_allowed=options.consoles_allowed,
        )
        self._no_preference_read_yet(options)
        self._no_speaker_known_yet()
        self._joined: dict[str, str] = {}
        """Device id to the address it was joined at: what the zone HOLDS, not what it should."""
        self._refused: dict[str, float] = {}
        self._owed = OwedEchoes()
        """Our own volume writes and ``/select`` calls whose answer has not come back yet. Each is
        answered by frames of exactly the shape a person makes, and those frames are not one."""
        self._out_of_multiroom: set[str] = set()
        """Boxes a person switched out of the zone by holding a thumb down on one of them.

        Mirrored into the saved state, because nothing a person can see records the decision and a
        restart that took the box back in would undo it silently. It is taken off the answer in
        ``_who_belongs``, which is the one place membership is decided."""
        self._last_reported = LastReported()
        """What the last pass or poll found, so a line is written when it changes and not on the
        passes in between - a pass runs for every frame a box sends."""
        self._believed: tuple[str, ...] = ()
        # The number the house is meant to be on; written only through _now_on.
        self._channel: str | None = None
        self._on_air: str | None = None
        """The channel number the station now running was started from, or nothing before one is.

        A different question from :attr:`_channel`, which is the channel the house is MEANT to be
        on: that one is written the moment a number completes, including when the zone is empty and
        nothing is started. This one is written where a channel is actually put on the zone, and it
        is what answers "is this already playing".

        A URL cannot answer it. MPD has ONE ``httpd`` output, so every MPD channel names the same
        address and what tells two of them apart is the playlist - which means a comparison of URLs
        reads a move from one audiobook to another as the same channel pressed twice. Measured in
        the flat 2026-09-21: eleven dials, every MPD-to-MPD one refused as "already playing it",
        and the only way through was to dial a radio channel in between."""
        self._channels = ChannelList()
        """The house's channels. Empty until the store is read or the seeding has run."""
        self._switched_on: list[str] = []
        """Device ids in the order they were first seen out of standby.

        The first of them seeds the channel list when there is none (user, 2026-09-07). The house
        should not have to carry the name of a box in a unit file, and the box somebody switches on
        is the box they are standing at. Boxes placed by one round of answers to "what are you
        playing" stand together, where the list had got to when the round opened, and among
        themselves in the registry's order, not in the order they replied; a box a frame reports
        switched on while the round is out goes after them (``ChannelBook._noted_switched_on``).
        """
        self._asked_for_presets: set[str] = set()
        """Boxes already asked for their presets, so none is asked twice.

        A box with nothing on its keys must not consume the chance - the next one switched on gets
        it - and it must not be asked again on every frame it sends either.
        """
        self._on = True
        self._no_volume_moved_yet(idle_minute_s=idle_minute_s)
        self._nothing_has_been_pressed_yet(options)
        self._lock = asyncio.Lock()
        self._seeding = asyncio.Lock()
        """Its own lock, because seeding deliberately runs OUTSIDE ``_lock`` and is still called
        from two independently scheduled tasks - the registry poll and the pass."""
        self._wanted = asyncio.Event()
        """Set by anything that changes the answer, cleared by the pass that acts on it."""
        self._no_channel_starting_yet()

    def _no_library_station_yet(self, ports: ZoneServicePorts, *, log: LogFn) -> None:
        """The station library's side of the dial: the probe, and no library station chosen yet."""
        self.probe = ports.open_probe(log=log)
        """Asks a library station for audio before the zone is switched to it (``LibraryBook``)."""
        self._library_channel: Channel | None = None
        """The library station the house is on while :attr:`_channel` is a library number.

        A library number is resolved through the store, never from the house list, and its station
        is asked for audio before it is kept here - when it was dialled, or when a restart resolved
        the remembered number. So nothing here was not heard in this run: the pass that takes a box
        in plays it, and a box switched out of multiroom is handed it only after it is asked once
        more (``_on_its_own``). None while :attr:`_channel` is a library number means no station of
        its shelf gave audio, and the house plays nothing until the pass asks the shelf again
        (``library.ask_again_s``) or the next dial. Set only through :meth:`_now_on`."""
        self._remembered_asked_at: float | None = None
        """When the last asking of a remembered library number ended (monotonic), None before one.

        The next is due ``library.ask_again_s`` after it, counted from its END, so a shelf whose
        every station takes ``library.no_audio_s`` to give up on is still asked at that pace."""
        self._asking_again: asyncio.Task[None] | None = None
        """The task asking a remembered library number again, while one runs; never two at once."""
        self._dials_asked: int = 0
        """How many numbers have completed; each keeps the count it completed at as its ticket."""
        self._dial_named_at: dict[str | None, int] = {}
        """The ticket of the latest completed number that named a channel, per audience.

        A library number is asked about before it is booked, which takes up to
        ``library.no_audio_s`` a station. A number completed meanwhile FOR THE SAME AUDIENCE that
        names a channel is the later wish, and the earlier one gives way to it; one that names
        nothing (a mistyped number) is no wish at all and leaves the earlier one be. The audience
        is who a number plays for (:meth:`_audience_of`), so a box out of multiroom dialling for
        itself never overtakes a number dialled for the zone, nor the zone's numbers its own."""
        self._heading_for: dict[str | None, str] = {}
        """Per audience, the permanent number of a library station its latest number is asking.

        Next and previous step from here while it is set, because that audience is going there: a
        step read from what still plays would step from the same station twice when two presses
        land inside one station's asking. Keyed like :attr:`_dial_named_at`, so where a box on its
        own is heading never moves a step in the zone."""

    def _now_on(self, number: str | None, *, heard: Channel | None) -> None:
        """The number the house is meant to be on, and for a library number the station heard for it.

        The one place the two are written, so a house number never keeps the library station of a
        number dialled before it.
        """
        self._channel = number
        self._library_channel = heard if number is not None and reserved_for_the_library(number) else None

    def _no_channel_starting_yet(self) -> None:
        """The channel starts in flight, and what orders them: nothing has been started yet."""
        self._starts_asked: int = 0
        """How many channel starts have begun; each start keeps the count it began at as its token.

        A start that finds the count moved on has been overtaken by a later one, and gives up
        rather than load MPD or take the zone after it (``ZoneReconcile._start_the_channel``)."""
        self._headed_for: str | None = None
        """The channel number the LATEST start is putting on the zone, while it is still under way.

        :attr:`_on_air` is written only once a start has won, so until then it names the channel the
        zone is about to leave. What asks which channel the zone is on asks
        ``ZoneReconcile._channel_of_the_zone``, which reads this first."""
        self._mpd_lock = MpdLock()
        """Held across EVERY exchange with MPD: a channel start's MPD half, a file step, the pause,
        the idle watch and the stand-down. Taken inside the pass's lock where both are held, and
        waited for only a short while there (``MpdLock``): everything the house does waits behind
        that one.

        There is one control connection: two coroutines reading it at once fail with 'readuntil()
        called while another coroutine is already waiting', and two loads interleaved
        on it, or landing in the wrong order, leave the zone carrying one channel's playlist under
        another's name, since every MPD channel names the one ``httpd`` url."""
        self._pass_owed: asyncio.Task[None] | None = None
        """The one wait for a busy MPD that ends in another pass, for a channel a pass could not start."""
        self._starting: set[asyncio.Task[object]] = set()
        """Channel starts and library dials running on their own, so a gesture never waits behind one.

        A start waits up to ten seconds for somebody else's server, and ``ZoneMaster.play`` is
        built for several of them at once - the newest wins and the older ones give up. Held here
        only because asyncio keeps a weak reference to a task, so one nobody holds can be
        collected while it is still fetching.
        """
        self._page_box_locks: dict[str, asyncio.Lock] = {}
        """One lock per box the page has switched or moved, taken around reading its power and acting on it.

        POWER toggles: two requests for one box that both read standby before either pressed would
        press twice and leave it off. One entry per listed box, so it stays as small as the house."""
        self._power_on_watches: dict[str, asyncio.Task[None]] = {}
        """The page's check, per box it switched on, that the box really came on.

        Cancelled when the house switches the box off again inside the check's window: the box
        then sleeps for a reason, and the check would read it as an on that never happened."""
        self._page_dials: set[asyncio.Task[object]] = set()
        """The plays and steps the web page has under way, counted so that it can only have a few."""
        self._page_steps = asyncio.Lock()
        """Held while a step from the web page finds out where it leads, so that the next one starts there.

        The keys need none: the one dialling loop reads them in turn. Two requests of the page run
        side by side, and both would step from the station the house is still on."""
        self._page_waits: dict[int, PageWait] = {}
        """The plays and steps of the page a later wish or an Off may still end, by ticket.

        Kept apart from :attr:`_page_dials` because one is in here only until its booking begins: a
        number already being booked is finished, or the zone could be left half moved."""
        self._page_off_at: int = 0
        """The ticket of the page's latest pause or power off, 0 before one: every play or step of the
        page under it is ended.

        A count of its own, because a pause or a power off tapped while nothing plays changes nothing
        the play could see, and a play waiting since before it would start the house again."""
        self._stopping: bool = False
        """Set once the service's stop has begun: a play or step the page starts after the clean-up
        of the channel starts would be ended by nobody."""

    def _no_zone_held_yet(self, options: ServiceOptions) -> None:
        """No master yet, and the one resolver every master of this run and every ``/select`` share.

        One group because they are one subject, the zone's: what holds it, and what completes the
        location of the station it is handed.
        """
        self.master: ZoneMasterPort | None = None
        """The zone, and only while the switch is on; ``None`` means we are standing down."""
        self.locations = self.ports.open_locations(options.registry_url, log=self.log)
        """What completes a relative Orion channel url, for every master this run holds and every ``/select``.

        One for the whole run rather than one per master, because a box out of multiroom dials for
        itself while nobody holds the house, and its ``/select`` must name the same base the zone's
        fetch does. Building it reads nothing: the start warms it (``ZoneService._start_up``), in
        the background, so the run's first station can be shown to a speaker absolute."""

    def _no_speaker_known_yet(self) -> None:
        """The speaker book at its empty start: who the boxes are, and what has been asked of them.

        One group because they are one subject, ``SpeakerBook``'s: the registry fills the book, each
        box in it gets an observer, and each is asked once what it is playing.
        """
        self._speakers: dict[str, Speaker] = {}
        self._held_aside: dict[str, Speaker] = {}
        """Consoles the registry lists and nobody allowed: shown on the page, never watched or sent anything."""
        self._observers: dict[str, asyncio.Task[None]] = {}
        self._not_asked_yet: set[str] = set()
        """Boxes to be asked what they are playing: every box the registry lists for the first time.

        Everything else the service knows arrives in a frame a box CHOSE to send, so a box it has
        never asked reads its first frame after a wake as "playing its own radio" rather than as the
        wake it is. At start that is every box; after it, a box added to the device list mid-run,
        or a console a preference has just allowed and the registry read then lets in."""
        self._channel_opened: set[str] = set()
        """Boxes whose notification channel has opened at least once this run.

        A later OPEN is the channel coming BACK: while it was down the box could be switched at its
        own key, and it says a change once and keeps none for later. So such a box is asked again
        (``SpeakerBook._channel_back``); its first OPEN is not, because the start-up question or
        the round after the registry first listed it asks it anyway."""
        self._did_not_answer: set[str] = set()
        """Boxes whose last question "what are you playing" went unanswered.

        Said in the log once, when a box stops answering, not on every poll that asks it again."""
        self._rounds_out = 0
        """How many rounds of "what are you playing" are waiting for answers; the list is not seeded meanwhile.

        A count rather than a flag, although only one round is ever out: where a round's answers go
        in ``_switched_on`` depends on that - each round keeps its place as a position, and a second
        round inserting ahead of it would move it - so ``SpeakerBook`` refuses a second round while
        this is not zero, out loud. A change that wants two rounds to overlap has to revisit
        ``_AskedTogether`` first."""
        self._source_frames: dict[str, int] = {}
        """How many frames of its own each box has named its source in, counted by the reader.

        What decides whether an answer to "what are you playing" is still news. A frame the box
        sent after the question went out is newer than the answer, so the answer is dropped rather
        than read over it (``SpeakerBook._ask_what_it_is_playing``). A count rather than the frame's
        ``received_at``, because the order the reader took things in cannot be undone by a wall
        clock set back between the question and the frame. Not ``Membership``'s ``last_seen``: that
        one also moves on a state report that says nothing about the source."""
        self._last_source_frame: dict[str, SpeakerEvent] = {}
        """The newest frame in which each box named its source, kept beside the count above.

        What a dropped STANDBY answer is read against: when that frame names something else, the
        box was switched on after it was asked, and the two together are the wake neither one is
        alone (``SpeakerBook._ask_what_it_is_playing``)."""
        self._registry_wanted = asyncio.Event()
        """Set when the registry must be read before the next poll: a console has just been allowed, or a
        box whose channel came back must be asked what it plays (the round runs after the read).

        The registry read is where a console is let into the speaker book, so without this one
        allowed mid-run is not even watched until the poll comes round, 30 s in the house."""

    def _no_preference_read_yet(self, options: ServiceOptions) -> None:
        """The six preferences as the options give them, before the house database has been read.

        One group because they are one subject: what the service runs on, which stored rows decided
        it, and what has already been said about them. The rows are laid over at start
        (``PreferenceBook._take_the_preferences``), which is also where each one is first said.
        """
        self._preferences = options.preferences
        """The six preferences the service is using: the options, with the house database's rows laid over them."""
        self._set_by: dict[PreferenceName, PreferenceRow] = {}
        """Which preferences a stored row decides, and that row: what the log names as the source."""
        self._preference_rows: tuple[PreferenceRow, ...] = ()
        """The rows as last taken in, so a poll that finds them unchanged resolves nothing and says nothing."""
        self._rejected_seen: set[tuple[str, str]] = set()
        """(name, text) of every stored row already named as ignored, so it is said once, not every poll."""

    def _no_volume_moved_yet(self, *, idle_minute_s: float) -> None:
        """Every volume this service takes away or moves, at its empty start.

        One group for the same reason as the presses below: they are one subject, and it is the
        whole of ``VolumeGuard`` - a box turned down while it is taken in and the fade that puts it
        back, and the house volume a person moves from one box that every other box follows.
        """
        self._fading: dict[str, asyncio.Task[None]] = {}
        """The put-it-back task per box, held so it is not garbage collected mid-fade, and so the
        pass can tell a fade in progress from a mute that was abandoned."""
        self._muted: dict[str, int] = {}
        """Boxes turned down to zero while they are taken in, and the volume each was on.

        Mirrored into the saved state, because the one failure this feature can cause is a speaker
        left silently at zero, and that reads as broken hardware rather than as a service that
        stopped halfway."""
        self._house_volume = HouseVolume()
        """The level every box last reported, and whose tapped thumb has the volume keys now."""
        self._owed_volume: dict[str, int] = {}
        """House-volume steps a box missed while it was off, taken when it next joins.

        Mirrored into the saved state: the house can be turned up hours before a box is switched on,
        and a restart in between must not forget Room1 is owed it."""
        self._levels_before_it_missed: dict[str, dict[str, int]] = {}
        """Where the boxes that took the owed steps stood before the first of them, per box that owes.

        Compared at the join with where they stand by then (``kept_of``). Not in the saved state:
        after a restart nobody can say what became of the steps before it, and a box takes those in
        full."""
        self._house_steps: dict[str, int] = {}
        """Steps a box in the zone is to be moved by and has not been written yet, per device id.

        Steps rather than levels, so that a report of one of our own writes arriving between two
        steps cannot put a level from before the first step under the second."""
        self._house_targets: dict[str, int] = {}
        """The level the write task of a box is putting it at, while that task runs."""
        self._house_writers: dict[str, asyncio.Task[None]] = {}
        """The one write task per box, so the steps of a held volume key queue up behind it rather
        than racing it - a held key reports about every 300 ms."""
        self._level_reads: dict[str, asyncio.Task[None]] = {}
        """The one question for its volume per box that is on and whose level nobody has heard."""
        self._level_asked_at: dict[str, float] = {}
        """``time.monotonic()`` when each box was last asked for its volume that way."""
        self.idle_minute_s = idle_minute_s
        """How long one minute of ``membership.idle_off_min`` lasts: 60 seconds, outside a test.

        The idle time is a whole number of minutes of at least one, so a test that must see the
        house switch its speakers off in seconds shortens the minute here instead."""
        self._paused_at: float | None = None
        """``time.monotonic()`` when the page's Stop paused the house, None while it is not paused.

        Paused, every box in the zone is at zero with its level in :attr:`_muted`, and nothing that
        puts a noted level back does so until the pause ends. Not saved: a restart is not paused,
        and it puts the noted levels back as it does after any join that did not finish."""
        self._quiet_since: float | None = None
        """``time.time()`` when the pause had taken every box to zero, None before that and unpaused.

        A volume report from before it is of a hand that turned the box before the house was quiet,
        which is not a wish to end the pause."""
        self._turned: set[str] = set()
        """Boxes a hand turned to end the pause, until the level put back at them has settled."""
        self._mpd_paused: str | None = None
        """The MPD channel the pause holds in MPD, whose place a play of that same number goes back to."""

    def _nothing_has_been_pressed_yet(self, options: ServiceOptions) -> None:
        """Everything that remembers what somebody is in the middle of doing, at its empty start.

        One group and one method because they are one subject: a digit buffer per speaker, which
        selections were a person rather than our own voice, how long each thumb has been held, and
        a calibration that may be running. They are created together because they MEAN the same
        thing together - at the start of a run nobody has pressed anything - and because a
        constructor that lists every field the service has in one run reads as a list rather than
        as the handful of things a service is.
        """
        self._dialler = Dialler(window_s=options.dial_window_s)
        self._presses = Presses()
        """Which selections a person made. A selection the master caused looks exactly like a
        press, so nothing here reaches the dialler until the box says a human touched it."""
        self._longpresses = LongPresses(threshold_s=options.hold_threshold_s)
        """Which keys are down, for every key rather than only the thumbs.

        One rule tells a tap from a hold for all of them. A key released inside the hold threshold
        is a tap; one still down when it passes is a hold, and the waiting loop acts on it then
        rather than when the finger comes up (user, 2026-09-20). The threshold is its own number,
        not the dialling window (user, 2026-09-24): the window measures the pause between two keys,
        this how long one is down, and a calibration measures both on the same presses."""
        self._calibration = Calibration()
        """One calibration at a time for the whole house: the numbers it writes are one setting each."""
        self._gesture = Gesture()
        self._dialled = asyncio.Event()
        """Set when a digit lands, so the dialling worker recomputes its deadline rather than
        sleeping through a number that is still being typed - and when the preferences ask for a
        window and hold, so a worker that is idle hands them over at once."""
        self._dial_numbers_wanted: tuple[float, float] | None = None
        """A window and hold the preferences asked for, held until nobody is dialling or holding a key."""

    async def _write_down(self, believed: frozenset[str]) -> None:
        """Record who the zone belongs to, so that a restart does not start from nothing.

        Sorted, because a set has no order and a file that reshuffles itself reads as one that
        changed. The switch is deliberately not part of this: it says whether we are holding the
        house, not who is in it, and a service that emptied the record on the way out would come
        back to an empty house.
        """
        ordered = tuple(sorted(believed))
        if ordered == self._believed:
            return
        self._believed = ordered
        await self._save_the_state()
        self.log("state", f"the zone belongs to: {', '.join(ordered) or 'nobody'}")

    async def _save_the_state(self, *, within_s: float | None = None) -> None:
        """Write down what a restart starts from, and return once it is written.

        For every caller that may wait, which is every caller but the reader's. Awaiting is what
        keeps an order some of them depend on: a join writes a box's level down BEFORE it mutes
        the box, so a service that dies in between still finds the level on its next start. A
        failed write raises here, as the store's own did, and the caller says it with what it was
        doing - nothing is said here as well, or one failure would be two lines.

        ``within_s`` bounds the WAIT, never the write: past it ``TimeoutError`` is raised and the
        write stays queued, because the store keeps a write it was asked for whoever stops waiting
        for it, and says its failure itself when nobody is left to hear it. That is what lets the
        stand-down go on to the dissolve while a database that stopped answering holds the save.
        """
        write = self._write_the_state()
        async with asyncio.timeout(within_s):
            await write

    def _queue_the_state(self) -> None:
        """Write down what a restart starts from, queued NOW behind any save still on its way, unawaited.

        The reader calls this and goes on, because the reader may never wait. A failure there has
        nobody to raise into, so it is said here; the service goes on, and nothing is lost for good
        by one, because every save writes the whole state and the next writes this one's.
        """
        self._write_the_state().add_done_callback(self._say_a_state_write_failed)

    def _write_the_state(self) -> asyncio.Future[None]:
        """Queue a save of the state as it is at this call, and hand back its answer.

        One writer, so the two halves cannot drift: membership changes and a dialled channel both
        land here, and writing only on a membership change would have lost every channel somebody
        dialled without the zone also changing. The state is taken at the call and the store
        writes saves in the order they were queued, so the house always ends on the latest one.
        Never raises: the store's refusal, a store that is not open included, is in the answer.
        """
        return asyncio.ensure_future(
            self.store.save_state(
                ZoneState(
                    channel=self._channel,
                    members=self._believed,
                    muted=dict(self._muted),
                    out_of_multiroom=tuple(sorted(self._out_of_multiroom)),
                    positions=dict(self._positions),
                    owed_volume=dict(self._owed_volume),
                ),
            )
        )

    def _say_a_state_write_failed(self, write: asyncio.Future[None]) -> None:
        """Say a save nobody awaits that failed."""
        if write.cancelled():
            return
        failure = write.exception()
        if failure is not None:
            self.log(ERROR_KIND, f"the house state was not saved ({type(failure).__name__}: {failure})")

    def _audience_of(self, device_id: str | None) -> str | None:
        """Who a number completed at ``device_id`` plays for: None for the zone, the box itself while it is out.

        The house's web page is no box (None) and always speaks for the zone.

        Read when the number COMPLETES. A box that goes in or out of multiroom while its library
        number is still being asked keeps the audience it dialled for in the supersede check; where
        the station then goes is decided at the booking, under the pass lock, as for every number.
        """
        return device_id if device_id in self._out_of_multiroom else None

    def _names(self, device_ids: Sequence[str]) -> str:
        """The boxes named the way a person reads them, for one log line about several of them."""
        return ", ".join(self._name(device_id) for device_id in device_ids)

    def _name_of(self, address: str) -> str:
        """What to call a box the master knows only by address."""
        for device_id, joined_at in self._joined.items():
            if joined_at == address:
                return self._name(device_id)
        return address

    def _the_window_is_now(self, window_s: float) -> None:
        """Set the dialling window: how long the pause after a key may be before the digits are read."""
        self._dialler.window_s = window_s

    def _the_hold_is_now(self, hold_s: float) -> None:
        """Set the hold threshold: how long a key must stay down to be held rather than tapped."""
        self._longpresses.threshold_s = hold_s

    def _who(self, device_id: str | None, *, peer: str | None = None) -> str:
        """Who asked, for a log line: the box by its name, or the web page and the browser's address on it."""
        if device_id is not None:
            return self._name(device_id)
        return "the page" if peer is None else f"{peer} on the page"

    def _name(self, device_id: str) -> str:
        """What to call a box in the log; its id if the registry has never named it."""
        speaker = self._speakers.get(device_id)
        return speaker.name if speaker is not None else device_id
