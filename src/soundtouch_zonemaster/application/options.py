"""Every validated option set the two programs run on, and the constants that default them.

One record per program - :class:`Options` for the prototype, :class:`ServiceOptions` for the
service - built once at the boundary and handed down. The rest of the program is given the record
and never a loose mapping of CLI values, whose entries are ``Any``: a body that reads them is
unchecked however strict the type checker is set.

**The invariants that are pure live here; the ones that need the world do not.** A device id that
is not twelve hex digits is not a device id, and a dialling window outside the measured bounds is
not a window, so both are refused in ``__post_init__`` with the message and exit code they always
had. Whether the database's directory EXISTS, and whether a named address is a speaker this
house never touches, are questions about the machine rather than about the option set; they are
refused at the CLI boundary, with the same message and the same code.
"""

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from ..domain.dialling import WINDOW_DEFAULT_S
from ..domain.housevolume import MAX_PAGE_STEP, PAGE_STEP
from ..domain.library import MAX_VOTES, UNPACK_RATIO, LibraryDeadlines, ShelfOrder, is_country_code, is_repo_name
from ..domain.longpress import HOLD_THRESHOLD_DEFAULT_S
from ..domain.membership import UNREACHABLE_TIMEOUT_S
from ..domain.preferences import FADE_DEFAULT_S, HousePreferences, PreferenceName
from ..domain.switch import POLL_S
from ..domain.webaccess import (
    AllowedSubnets,
    HostNameError,
    ListenAddressError,
    PageAddress,
    SubnetError,
    parse_host_names,
    parse_listen_address,
)
from .outcome import ExitCode, OptionsError, device_id_or_refuse, preference_or_refuse, tcp_port_or_refuse

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ..domain.enums import Encryption, JoinMode
    from ..domain.secret import Secret

__all__ = [
    "DEFAULT_BASE_URL",
    "IDLE_OFF_MIN",
    "LIBRARY_ASK_AGAIN_S",
    "LIBRARY_COUNTRY_FLOOR",
    "LIBRARY_DOWNLOAD_DEADLINE_S",
    "LIBRARY_FALLBACK_TRIES",
    "LIBRARY_LATEST_DEADLINE_S",
    "LIBRARY_MAX_ARCHIVE_MB",
    "LIBRARY_NO_AUDIO_S",
    "LIBRARY_REPO",
    "LIBRARY_SETTLE_S",
    "LIBRARY_WORLD_FLOOR",
    "MAX_CHANNELS_BYTES",
    "MPD_HOST",
    "MPD_PORT",
    "MPD_REWIND_S",
    "RECONNECT_BACKOFF_S",
    "REGISTRY_POLL_S",
    "WEB_PORT",
    "WS_PORT",
    "ZONE_PORTS",
    "ChannelPolicy",
    "ChannelsExport",
    "ChannelsText",
    "Options",
    "ServiceOptions",
    "allowed_subnets_or_refuse",
    "default_device_id",
    "host_names_or_refuse",
    "house_countries_or_refuse",
    "shelf_order_or_refuse",
]


DEFAULT_BASE_URL = "http://127.0.0.1:8000"
"""Where the replacement service answers inside the container the zone service runs in.

A loopback address on purpose: both live in the same container, so this read crosses no network
and cannot be reached from the LAN.
"""

WS_PORT = 8080
"""Where a speaker's notification channel listens. Overridable per observer so a test can bind an
ephemeral port; nothing in the program passes anything but the default."""

RECONNECT_BACKOFF_S = (1.0, 2.0, 5.0, 10.0)
"""How long to wait before trying again, by attempt, holding at the last value.

A speaker being away for minutes is normal, so this climbs to something that does not hammer a
box that is simply out of range, and never gives up.
"""

MPD_HOST = "127.0.0.1"
"""Where the Music Player Daemon answers its control protocol.

The loopback, like the registry above and for the same reason: MPD runs beside this service, and
the sound it serves reaches the speakers as an ordinary HTTP stream rather than through here. It
is a setting all the same, because which machine holds the house's music is a deployment question
and the three ways of arranging that - a bind mount, a network mount, a copy - are the user's
decision of 2026-09-20.
"""

MPD_PORT = 6600
"""MPD's own default control port, and what a house that has not changed it answers on."""

WEB_PORT = 8400
"""Where the house's web page answers, on ``bind_ip`` or ``web.bind_ip``, once ``web.allowed_subnets`` names a subnet.

Clear of every port the house's machine was seen to use: the zone's five, MPD's control and httpd
ports, the registry's. A deployment checks it is free before turning the page on."""

ZONE_PORTS: Final = frozenset({8090, 40002, 40003, 40005, 40030})
"""The ports the zone master binds on ``bind_ip``; the page may not take one of them."""

MAX_CHANNELS_BYTES = 4 * 1024 * 1024
"""The largest channel-list document ``channels import`` reads, from a file or from standard input.

A channel is about 200 to 300 bytes in the exported document, so this is more than ten thousand
channels, where a house has a few dozen and one person builds them by hand. It exists so that an
endless pipe or the wrong file (a recording, a disk image) is refused rather than read into memory
to the end, and it is no setting because no real list comes near it."""
MPD_REWIND_S = 20.0
"""How far back a channel starts when the house comes back to it, in seconds.

The overlap an audiobook wants (user, 2026-09-20): somebody returning hears their way back in
rather than landing mid-sentence. Twenty seconds because that is about a sentence and a half of
speech, and being a few seconds generous costs a listener nothing while being short costs them the
thread. An offset shorter than this starts that same file again rather than stepping into the one
before it, which is a different recording."""

LIBRARY_REPO = "bitranox/soundtouch-zonemaster-stations"
"""The public data repo the curator writes the station library to every night."""
LIBRARY_MAX_ARCHIVE_MB = 50
"""Many times the archive's size, which is a few megabytes; a larger one says something is wrong upstream."""
LIBRARY_WORLD_FLOOR = 50
"""Equal to the curator's own ``world_floor`` (``tools/curate_stations.toml``); a test holds it."""
LIBRARY_COUNTRY_FLOOR = 5
"""Equal to the curator's own ``country_floor``: below it a station is not in the library at all."""
LIBRARY_LATEST_DEADLINE_S = 30.0
"""The whole ask for the newest commit: a connect, a TLS handshake and 41 bytes."""
LIBRARY_DOWNLOAD_DEADLINE_S = 600.0
"""The whole download. The archive is a few megabytes; 600 s still carries the default cap
(``library.max_archive_mb``, 50 MB) at about 90 KB/s, and a stall ends here rather than never."""
LIBRARY_SETTLE_S = 60.0
"""How long after the start the first library update waits. The start is when the house is
busiest - the registry read, every box asked what it is playing, the zone taken - and the replace
holds the store's one thread for about a second, which every dial and save would queue behind."""
LIBRARY_NO_AUDIO_S = 5.0
"""How long a dialled library station has to send its first audio frame before the house gives up
on it. Its own fetch waits ten seconds and then plays whatever came; a probe that hears nothing in
five tells a person at the box within one breath that this station is gone."""
LIBRARY_FALLBACK_TRIES = 3
"""How many further stations of the same shelf the house asks when the dialled one gives no audio.
Each costs up to ``LIBRARY_NO_AUDIO_S``, so three is twenty seconds at worst, not a silent minute."""
LIBRARY_ASK_AGAIN_S = 60.0
"""How long the house waits, after a remembered library number found no station that gave audio,
before it asks that number's shelf again while a box is on. A start after a power cut is often
quicker than the uplink or the router's DNS, and a minute is soon enough to be heard before anybody
gives up and dials, and rare enough that a shelf truly gone costs a line a minute per station asked."""

IDLE_OFF_MIN = 30.0
"""How long the house may be paused, or an own channel stand at its end, before every speaker in
multiroom is switched off; 0 means never.

Half an hour: long enough for a pause somebody comes back to, short enough that a house left
paused in the evening is not standing on all night."""

REGISTRY_POLL_S = 30.0
"""How often the device list is read again.

Slow, because it is how the service learns of a box that has appeared or moved, and nothing that
has to happen quickly waits for it: what a speaker is doing arrives on its own channel in
milliseconds.
"""


_MIB = 1024 * 1024
_LAST_MINUTE_OF_THE_DAY = 24 * 60 - 1
_LARGEST_ARCHIVE_MB = 1024
_LONGEST_LATEST_DEADLINE_S = 300.0
_LONGEST_DOWNLOAD_DEADLINE_S = 3600.0
_LONGEST_SETTLE_S = 3600.0
_LONGEST_NO_AUDIO_S = 60.0
_MOST_FALLBACK_TRIES = 10
_SHORTEST_ASK_AGAIN_S = 1.0
_LONGEST_ASK_AGAIN_S = 3600.0


def _library_refusal(key: str, rule: str, value: object) -> OptionsError:
    return OptionsError(f"refused: library.{key} must be {rule}, not {value!r}", exit_code=ExitCode.REFUSED)


def _library_or_refuse(options: ServiceOptions) -> tuple[str, ...]:
    """Refuse a library setting outside its bounds, naming it by its config key.

    Hands back the house countries folded to upper case and kept once, in the order given: a
    station line writes its country in capitals, so ``at`` would otherwise match nothing.
    """
    if not is_repo_name(options.library_repo):
        raise _library_refusal("repo", "a GitHub repository written owner/name", options.library_repo)
    minute = options.library_update_minute
    if minute is not None and not 0 <= minute <= _LAST_MINUTE_OF_THE_DAY:
        raise _library_refusal("update_minute", f"a minute of the day, 0 to {_LAST_MINUTE_OF_THE_DAY}", minute)
    if not 1 <= options.library_max_archive_mb <= _LARGEST_ARCHIVE_MB:
        raise _library_refusal("max_archive_mb", f"1 to {_LARGEST_ARCHIVE_MB}", options.library_max_archive_mb)
    order = shelf_order_or_refuse(
        house_countries=options.library_house_countries,
        world_floor=options.library_world_floor,
        country_floor=options.library_country_floor,
    )
    return order.house_countries


_COUNTRY_LIST: Final = "a list of two-letter country codes"


def house_countries_or_refuse(house_countries: Iterable[str]) -> tuple[str, ...]:
    """The house countries folded to upper case and kept once, in the order given; else refused by name.

    A station line writes its country in capitals, so ``at`` would otherwise match nothing. A bare
    string is refused as a whole, whatever it holds: read as the iterable it also is, ``"AT"`` would
    be refused letter by letter and ``""`` taken for no country at all, and the environment layer
    hands a variable over as exactly such a string unless it is written as a list.
    """
    if isinstance(house_countries, str):
        raise _library_refusal("house_countries", _COUNTRY_LIST, house_countries)
    countries = tuple(dict.fromkeys(code.upper() for code in house_countries))
    for code in countries:
        if not is_country_code(code):
            raise _library_refusal("house_countries", _COUNTRY_LIST, code)
    return countries


def shelf_order_or_refuse(*, house_countries: Iterable[str], world_floor: int, country_floor: int) -> ShelfOrder:
    """The shelf order three library settings give, or the setting outside its bounds refused by name.

    The service's record checks its settings through here, and so does ``library show``, which reads
    the same three settings without a whole record: one rule, whichever command asks. The house
    countries are :func:`house_countries_or_refuse`'s.
    """
    countries = house_countries_or_refuse(house_countries)
    for key, floor in (("world_floor", world_floor), ("country_floor", country_floor)):
        if not 0 <= floor <= MAX_VOTES:
            raise _library_refusal(key, f"0 to {MAX_VOTES} votes", floor)
    return ShelfOrder(house_countries=countries, world_floor=world_floor, country_floor=country_floor)


def _library_timings_or_refuse(options: ServiceOptions) -> None:
    """Refuse a library deadline, the settle time, the fallback or the asking-again time outside its bounds.

    Each is refused by its config key. Every deadline must be more than 0, because an asyncio
    deadline of 0 gives up before the first byte - the no-audio time is one; the settle time may be
    0, which updates as soon as the service runs, and so may the fallback, which then tries no
    further station. The asking-again time starts at 1 s, not 0: it paces how often a remembered
    station that gave no audio is asked again, and 0 would ask it again the moment an asking ends.
    """
    for key, value, longest in (
        ("latest_deadline_s", options.library_latest_deadline_s, _LONGEST_LATEST_DEADLINE_S),
        ("download_deadline_s", options.library_download_deadline_s, _LONGEST_DOWNLOAD_DEADLINE_S),
    ):
        if not 0 < value <= longest:
            raise _library_refusal(key, f"more than 0 and at most {longest:g} seconds", value)
    if not 0 <= options.library_settle_s <= _LONGEST_SETTLE_S:
        raise _library_refusal("settle_s", f"0 to {_LONGEST_SETTLE_S:g} seconds", options.library_settle_s)
    if not 0 < options.library_no_audio_s <= _LONGEST_NO_AUDIO_S:
        rule = f"more than 0 and at most {_LONGEST_NO_AUDIO_S:g} seconds"
        raise _library_refusal("no_audio_s", rule, options.library_no_audio_s)
    if not 0 <= options.library_fallback_tries <= _MOST_FALLBACK_TRIES:
        rule = f"0 to {_MOST_FALLBACK_TRIES} stations"
        raise _library_refusal("fallback_tries", rule, options.library_fallback_tries)
    if not _SHORTEST_ASK_AGAIN_S <= options.library_ask_again_s <= _LONGEST_ASK_AGAIN_S:
        rule = f"{_SHORTEST_ASK_AGAIN_S:g} to {_LONGEST_ASK_AGAIN_S:g} seconds"
        raise _library_refusal("ask_again_s", rule, options.library_ask_again_s)


def allowed_subnets_or_refuse(given: Iterable[str]) -> tuple[str, ...]:
    """The page's subnets written canonically, or refused naming ``web.allowed_subnets``.

    The boundary calls this for a bare string before pydantic would call it "a valid tuple", so the
    service refuses one configuration in one set of words wherever the value came from.
    """
    try:
        return AllowedSubnets.parse(given).texts()
    except SubnetError as exc:
        message = f"refused: web.allowed_subnets {exc}"
        raise OptionsError(message, exit_code=ExitCode.REFUSED) from None


def host_names_or_refuse(given: Iterable[str]) -> tuple[str, ...]:
    """The names the page answers to besides its address, or refused naming ``web.host_names``."""
    try:
        return parse_host_names(given)
    except HostNameError as exc:
        message = f"refused: web.host_names {exc}"
        raise OptionsError(message, exit_code=ExitCode.REFUSED) from None


def _listen_address_or_refuse(given: str) -> str:
    """The page's own listen address written canonically, empty kept empty, or refused naming ``web.bind_ip``.

    Empty is the absent setting, not an address: the page then binds ``bind_ip`` exactly as it did
    before the setting existed.
    """
    if not given:
        return ""
    try:
        return parse_listen_address(given)
    except ListenAddressError as exc:
        message = f"refused: web.bind_ip {exc}"
        raise OptionsError(message, exit_code=ExitCode.REFUSED) from None


def _volume_step_or_refuse(step: int) -> None:
    """Refuse a volume step the page could not ask for, by its config key."""
    if not 1 <= step <= MAX_PAGE_STEP:
        message = f"refused: web.volume_step must be 1 to {MAX_PAGE_STEP}, not {step}"
        raise OptionsError(message, exit_code=ExitCode.REFUSED)


def _web_or_refuse(options: ServiceOptions) -> tuple[str, ...]:
    """Refuse a web port the zone or MPD uses, then hand back the subnets written canonically."""
    tcp_port_or_refuse(options.web_port, what="the web port")
    taken = ZONE_PORTS | {options.mpd_port}
    if options.web_port in taken:
        ports = ", ".join(str(port) for port in sorted(taken))
        message = f"refused: web.port must be a port the zone and MPD do not use ({ports}), not {options.web_port}"
        raise OptionsError(message, exit_code=ExitCode.REFUSED)
    return allowed_subnets_or_refuse(options.web_allowed_subnets)


def _hold(record: object, name: str, value: object) -> None:
    """Put the normalised form of a field back on a frozen record, from its own ``__post_init__``.

    ``object.__setattr__`` is the documented way a frozen dataclass sets a field after its
    ``__init__``; it is wrapped so each use says which field is being normalised, not how.
    """
    object.__setattr__(record, name, value)


def default_device_id() -> str:
    """This host's MAC as a speaker-shaped device id."""
    return f"{uuid.getnode():012X}"


@dataclass(frozen=True, slots=True, kw_only=True)
class ChannelPolicy:
    """Where a speaker's channel is, and how patiently a lost one is retried.

    The two travel together because neither is ever set in the program: a real box answers on
    :data:`WS_PORT` and the backoff above is the one the flat needs. They exist so a test can bind
    an ephemeral port and not wait out a real retry, and keeping them in one record says that in
    the signature rather than in a comment.
    """

    port: int = WS_PORT
    backoff_s: tuple[float, ...] = RECONNECT_BACKOFF_S


@dataclass(frozen=True, slots=True, kw_only=True)
class Options:
    """One validated run of the zone master."""

    bind_ip: str
    device_id: str
    slaves: tuple[str, ...]
    preset_from: str
    preset: int
    preset2: int
    switch_after: float
    duration: float
    encryption: Encryption
    late_slaves: tuple[str, ...]
    join_after: float
    join_mode: JoinMode
    ignore_selects: bool
    registry_url: str
    """``[registry] url``: the service whose BMX registry completes a relative Orion preset."""

    def __post_init__(self) -> None:
        """Refuse a device id that is not one, and hold the one that is in upper case.

        Folded HERE rather than only at the CLI boundary, because a record is also built by
        callers that are not the CLI, and a speaker's report of whose stream it plays is compared
        with this id exactly: kept lower-case, it would name the master as somebody else.

        The console refusal that used to sit beside this is NOT gone: it became a
        configured list of addresses this house never touches, checked at the CLI boundary
        where the configuration is read, with the same message and the same exit code.
        """
        _hold(self, "device_id", device_id_or_refuse(self.device_id))


@dataclass(frozen=True, slots=True, kw_only=True)
class ChannelsExport:
    """A channel list export, both faces of the same parse.

    One read of the store produces both fields, so ``count`` can never disagree with ``text``: a
    caller that read the count from a SECOND store read could see a different list than the one it
    just wrote, if a writer changed the store between the two.
    """

    text: str
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ChannelsText:
    """A channel-list document as ``channels import`` read it, from a file or from standard input.

    The bytes, not decoded text: how they are decoded is the document's own rule (a leading byte
    order mark belongs to the encoding). ``origin`` is what a refusal names, the path or the stream.
    """

    data: bytes
    origin: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceOptions:
    """One validated service: where it binds, what it plays, and the database it owns."""

    bind_ip: str
    device_id: str
    database: str
    """The house database: a URL, or a plain path meaning a SQLite file (``adapters/files/house_db.py``)."""
    database_password: Secret | None = None
    """The PostgreSQL password, handed to the driver as a connect argument and never put in the URL.

    ``None`` passes nothing, so libpq's own ``~/.pgpass``, ``PGPASSFILE`` and ``PGPASSWORD`` still
    apply. A SQLite database has no password, and the store refuses one given for it."""
    registry_url: str = DEFAULT_BASE_URL
    consoles_allowed: tuple[str, ...] = ()
    """Device ids of consoles that may be taken into the zone anyway.

    A Lifestyle console is otherwise left out and not even watched: an API POWER flips its input,
    so a service that reached it would change what somebody is doing in the room it stands in.
    """
    dial_window_s: float = WINDOW_DEFAULT_S
    """How long a speaker's digits are collected into one number before it is read.

    ONE setting for the house, not one per speaker: the design considered per-speaker and declined
    it. The bounds are measured (``domain/dialling.py``). A calibration at a speaker measures it on
    the person who presses, and what it measured outranks this value (``domain/calibration.py``).
    """
    hold_threshold_s: float = HOLD_THRESHOLD_DEFAULT_S
    """How long a key must stay down to be HELD rather than tapped (``domain/longpress.py``).

    Its own number rather than the dialling window (user, 2026-09-24): the window is the pause
    between two keys, this is how long one key is down. A calibration measures both on the same
    presses, and a measured threshold outranks this value the way a measured window does.
    """
    registry_poll_s: float = REGISTRY_POLL_S
    switch_poll_s: float = POLL_S
    unreachable_timeout_s: float = UNREACHABLE_TIMEOUT_S
    idle_off_min: float = IDLE_OFF_MIN
    """Minutes the house may be paused, or an own channel stand at its end, before every speaker in
    multiroom is switched off; 0 means never.

    A preference: a value set in the house database overrides this one while it is set."""
    channel_policy: ChannelPolicy = field(default_factory=ChannelPolicy)
    """Where a speaker's notification channel is and how patiently a lost one is retried."""
    mpd_host: str = MPD_HOST
    """Where MPD answers, for the channels whose sound is a stored playlist it holds.

    A house with nothing but radio channels never opens the connection, so a wrong value here
    costs nothing until somebody dials an MPD channel - which is also why it is not checked at
    startup: a service that refused to hold the zone because a daemon it may never need is absent
    would take the radio down with it."""
    mpd_port: int = MPD_PORT
    mpd_rewind_s: float = MPD_REWIND_S
    """How far back an MPD channel starts when the house comes back to it.

    Read when a place is resumed and never when one is written, so what is recorded stays where
    the house actually stopped and this can be changed at any time."""
    fade_s: float = FADE_DEFAULT_S
    """How long a joining box's volume climbs from zero back to its own level (``domain/preferences.py``).

    A preference: a value set in the house database overrides this one while it is set."""
    library_repo: str = LIBRARY_REPO
    """The GitHub data repo (``owner/name``) the station library is downloaded from."""
    library_update_minute: int | None = None
    """The minute of the day (0 to 1439) the daily library update runs at; ``None`` derives one
    from the device id, so houses sharing the data repo do not all ask it in the same minute."""
    library_max_archive_mb: int = LIBRARY_MAX_ARCHIVE_MB
    """The largest library archive the house downloads, in MiB; a larger one is refused."""
    library_house_countries: tuple[str, ...] = ()
    """ISO codes, in order of preference: their stations stand first on every style shelf, need
    only ``library_country_floor`` votes there, and their country shelves are numbered first."""
    library_world_floor: int = LIBRARY_WORLD_FLOOR
    """The votes any other country's station needs to stand on a style shelf. Equal to the
    curator's own ``world_floor`` (``tools/curate_stations.toml``), which a test holds."""
    library_country_floor: int = LIBRARY_COUNTRY_FLOOR
    """The votes a station needs to stand on a shelf at all: its country's, and a style shelf when
    its country is one of the house's."""
    library_latest_deadline_s: float = LIBRARY_LATEST_DEADLINE_S
    """How long the ask for the data repo's newest commit may take as a whole, in seconds."""
    library_download_deadline_s: float = LIBRARY_DOWNLOAD_DEADLINE_S
    """How long the download of the library archive may take as a whole, in seconds."""
    library_settle_s: float = LIBRARY_SETTLE_S
    """How long after the start the first library update waits, in seconds."""
    library_no_audio_s: float = LIBRARY_NO_AUDIO_S
    """How long a dialled library station has to send audio before the house gives up on it, in seconds."""
    library_fallback_tries: int = LIBRARY_FALLBACK_TRIES
    """How many further stations of the same shelf the house asks when the dialled one gives no audio."""
    library_ask_again_s: float = LIBRARY_ASK_AGAIN_S
    """How long after a remembered library number found no audio its shelf is asked again, in seconds."""
    web_bind_ip: str = ""
    """Where the house's web page listens; empty listens on ``bind_ip`` (``PageAddress.serving``).

    Its own setting because ``bind_ip`` is also the address the zone writes into what the speakers
    connect back to, so it must stay one concrete LAN address, while the page may want every
    address of the machine (``0.0.0.0``), a tailnet's among them. Who may open it is still decided
    by ``web_allowed_subnets`` and the ``Host`` check alone."""
    web_port: int = WEB_PORT
    """The port the house's web page answers on, on ``bind_ip`` or ``web_bind_ip``."""
    web_allowed_subnets: tuple[str, ...] = ()
    """The subnets whose hosts may open the page (``domain/webaccess.py``); empty means no page."""
    web_host_names: tuple[str, ...] = ()
    """Names a browser may call the page by besides its address (the ``Host`` header); none by default."""
    web_volume_step: int = PAGE_STEP
    """How far one press of the page's volume buttons moves every speaker in multiroom."""

    def __post_init__(self) -> None:
        """Refuse a device id that is not one, then every preference outside its bounds.

        In that order, because that is the order the refusals came in when they were field
        validators and a caller giving both a bad id and a bad value saw the id refused. The
        MPD port is checked between the window and the hold threshold, for that reason: it
        arrived with M3a, and putting it anywhere else would change which refusal an option
        set with two faults reports. The rewind, the fade-in and the consoles arrived later
        still, so they are checked after the ones above them. The preference bounds
        themselves live in one place, ``domain/preferences.py``, so a value can never be legal
        from one source and refused from the other.

        The device id and the consoles are HELD as the checks return them, in upper case, for the
        reason :class:`Options` gives: a record built outside the CLI must compare equal to what
        the registry and the speakers report.

        The web page's port, subnets and host names arrived after the library's settings, so they
        are checked last; the subnets and names are HELD as their checks write them, the subnets
        in canonical form, so the record compares equal however the configuration spelled them.
        The page's own listen address arrived after those and is checked after them, held the same
        way (``::0`` is held as ``::``). The volume step came after those, and the idle time after
        it, so they are checked last in that order.

        Whether the state file's directory exists is NOT checked here: it is a question
        about the machine rather than about the option set, and it is refused at the CLI
        boundary with the same message and the same exit code.
        """
        _hold(self, "device_id", device_id_or_refuse(self.device_id))
        preference_or_refuse(PreferenceName.WINDOW, self.dial_window_s)
        tcp_port_or_refuse(self.mpd_port, what="the mpd port")
        preference_or_refuse(PreferenceName.HOLD, self.hold_threshold_s)
        preference_or_refuse(PreferenceName.REWIND, self.mpd_rewind_s)
        preference_or_refuse(PreferenceName.FADE, self.fade_s)
        _hold(self, "consoles_allowed", preference_or_refuse(PreferenceName.CONSOLES, self.consoles_allowed))
        _hold(self, "library_house_countries", _library_or_refuse(self))
        _library_timings_or_refuse(self)
        _hold(self, "web_allowed_subnets", _web_or_refuse(self))
        _hold(self, "web_host_names", host_names_or_refuse(self.web_host_names))
        _hold(self, "web_bind_ip", _listen_address_or_refuse(self.web_bind_ip))
        _volume_step_or_refuse(self.web_volume_step)
        preference_or_refuse(PreferenceName.IDLE, self.idle_off_min)

    @property
    def shelf_order(self) -> ShelfOrder:
        """Which stations stand on a shelf of the station library, and in what order."""
        return ShelfOrder(
            house_countries=self.library_house_countries,
            world_floor=self.library_world_floor,
            country_floor=self.library_country_floor,
        )

    @property
    def library_deadlines(self) -> LibraryDeadlines:
        """How long each ask of the station library's data repo may take."""
        return LibraryDeadlines(latest_s=self.library_latest_deadline_s, download_s=self.library_download_deadline_s)

    @property
    def library_cap_bytes(self) -> int:
        """:attr:`library_max_archive_mb` in bytes: what the download refuses past."""
        return self.library_max_archive_mb * _MIB

    @property
    def library_unpacked_cap_bytes(self) -> int:
        """What an archive under :attr:`library_cap_bytes` may unpack to: that cap times ``UNPACK_RATIO``."""
        return self.library_cap_bytes * UNPACK_RATIO

    @property
    def page_access(self) -> AllowedSubnets:
        """Who may open the house's web page; empty means the page is off."""
        return AllowedSubnets.parse(self.web_allowed_subnets)

    @property
    def page_address(self) -> PageAddress:
        """Where the page listens (``web_bind_ip``, else ``bind_ip``; ``web_port``) and the names it answers to."""
        return PageAddress.serving(
            zone_ip=self.bind_ip, listen=self.web_bind_ip, port=self.web_port, names=self.web_host_names
        )

    @property
    def preferences(self) -> HousePreferences:
        """The six preferences as the options give them: what the house database's rows are laid over."""
        return HousePreferences(
            window_s=self.dial_window_s,
            hold_threshold_s=self.hold_threshold_s,
            rewind_s=self.mpd_rewind_s,
            fade_s=self.fade_s,
            consoles_allowed=self.consoles_allowed,
            idle_off_min=self.idle_off_min,
        )
