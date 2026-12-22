"""What the house's web page shows of the library and the house, as plain records.

The store fills them; the web adapter turns them into JSON. Every list here is capped where it is
defined, so an answer never grows with the size of the library.
"""

import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from .enums import SourceName
from .library import SHELF_KEYS, LibraryStation, LibraryStatus, Shelf, ShelfKind, is_country_code

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

__all__ = [
    "MAX_AFTER",
    "MAX_QUERY_CHARS",
    "PAGE_ROWS",
    "SEARCH_ROWS",
    "BoxReading",
    "Facet",
    "NowOn",
    "PageStatus",
    "PlayAnswer",
    "PlayOutcome",
    "SearchHit",
    "ShelfFilter",
    "ShelfPage",
    "ShelfRow",
    "ShelfSummary",
    "SpeakerLine",
    "SpeakerMode",
    "SpeakerPower",
    "SpeakerRefusal",
    "SpeakerRefusedError",
    "SpeakerState",
    "WaitReason",
    "fold",
    "power_of",
    "query_or_refuse",
    "speaker_lines",
]

PAGE_ROWS: Final = 50
"""Stations per page of a shelf list: a phone screen several times over, and a small answer."""
SEARCH_ROWS: Final = 30
"""Search hits per answer, best-voted first; a person refines the query rather than scrolling."""
MAX_QUERY_CHARS: Final = 64
"""Longer than any station name a person types."""
MAX_AFTER: Final = 100_000
"""Past the largest shelf the curator writes; a larger offset is no position on any shelf."""

_UNSEARCHABLE: Final = frozenset({"Cc", "Cs"})


def fold(text: str) -> str:
    """``text`` the way search compares it: no case, no accents, no width, in every script.

    NFKD splits an accented letter into the letter and its mark, the marks (category Mn) are
    dropped, casefold takes the case (German sharp s becomes ss), and NFKC folds width. An ASCII
    name takes the short way, which gives the same answer.
    """
    if text.isascii():
        return text.lower()
    decomposed = unicodedata.normalize("NFKD", text)
    bare = "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
    return unicodedata.normalize("NFKC", bare.casefold())


def query_or_refuse(text: str) -> str:
    """A search query folded, after trimming spaces; refused when too long or holding a control character."""
    trimmed = text.strip(" ")
    if len(trimmed) > MAX_QUERY_CHARS:
        message = f"a search of at most {MAX_QUERY_CHARS} characters"
        raise ValueError(message)
    if any(unicodedata.category(char) in _UNSEARCHABLE for char in trimmed):
        message = "a search with no control characters"
        raise ValueError(message)
    return fold(trimmed)


@dataclass(frozen=True, slots=True)
class ShelfSummary:
    """One shelf as a tile: its number to dial, its name (a style, or a country's code), its count."""

    shelf: Shelf
    number: str
    name: str
    stations: int


@dataclass(frozen=True, slots=True)
class ShelfFilter:
    """A shelf list narrowed to one country (on a style shelf) or one style (on a country shelf), or not."""

    country: str | None = None
    style: str | None = None

    def __post_init__(self) -> None:
        if self.country is not None and self.style is not None:
            message = "a shelf filter names a country or a style, not both"
            raise ValueError(message)
        if self.country is not None and not is_country_code(self.country):
            message = f"a country filter is two capital letters, not {self.country!r}"
            raise ValueError(message)
        if self.style is not None and self.style not in SHELF_KEYS:
            message = f"a style filter is a shelf key 11 to 66, not {self.style!r}"
            raise ValueError(message)

    @property
    def narrows(self) -> bool:
        """Whether this filter leaves out any station at all."""
        return self.country is not None or self.style is not None

    def fits(self, shelf: Shelf) -> bool:
        """Whether this filter means anything on ``shelf``: a country on a style shelf, a style on a country shelf."""
        if self.country is not None:
            return shelf.kind is ShelfKind.STYLE
        if self.style is not None:
            return shelf.kind is ShelfKind.COUNTRY
        return True


@dataclass(frozen=True, slots=True)
class ShelfRow:
    """One station of a shelf list: its permanent number there, and its short rank in the top six."""

    number: str
    short: str | None
    station: LibraryStation


@dataclass(frozen=True, slots=True)
class Facet:
    """One choice of a shelf's filter pulldown and how many stations it leaves."""

    value: str
    stations: int


@dataclass(frozen=True, slots=True)
class ShelfPage:
    """One page of a shelf list, with the filter's choices for the whole shelf."""

    summary: ShelfSummary
    only: ShelfFilter
    total: int
    facets: tuple[Facet, ...]
    rows: tuple[ShelfRow, ...]
    next_after: int | None


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A station a search found, with the number that dials it and the shelf that number stands on.

    The shelf is what a favourite names, so the page can mark and set the heart of a hit without
    asking again which shelf its number belongs to.
    """

    number: str
    station: LibraryStation
    shelf: Shelf


class SpeakerState(StrEnum):
    """What the page can truthfully say of a box: the service cannot tell standby from playing alone."""

    IN_MULTIROOM = "in_multiroom"
    ON_ITS_OWN = "on_its_own"
    NOT_IN_MULTIROOM = "not_in_multiroom"


class SpeakerPower(StrEnum):
    """Whether a box is on, by the last source it named: STANDBY is off, any other source is on."""

    ON = "on"
    STANDBY = "standby"
    UNKNOWN = "unknown"
    """The box has named no source since the service started, so the page offers it no button."""


class SpeakerMode(StrEnum):
    """Where the page asks one box to be: in the house's zone, or playing the house's channel alone."""

    MULTIROOM = "multiroom"
    ALONE = "alone"


class SpeakerRefusal(StrEnum):
    """Why the house did not do what the page asked of one box."""

    NO_SUCH_SPEAKER = "no_such_speaker"
    PROTECTED = "protected"
    """An API key or power flips this box's input (the Lifestyle console), so the house never sends it one."""
    OFF = "off"
    UNKNOWN = "unknown"


class SpeakerRefusedError(ValueError):
    """The page asked something of a box the house will not do, and why."""

    def __init__(self, refusal: SpeakerRefusal, device_id: str) -> None:
        self.refusal = refusal
        self.device_id = device_id
        super().__init__(f"speaker {device_id}: {refusal.value}")


def power_of(source: str | None) -> SpeakerPower:
    """What the page may say of a box whose last named source is ``source``; None is a box never heard."""
    if source is None:
        return SpeakerPower.UNKNOWN
    return SpeakerPower.STANDBY if source == SourceName.STANDBY else SpeakerPower.ON


@dataclass(frozen=True, slots=True, kw_only=True)
class BoxReading:
    """What the service knows of one box for the page: its name, whether it is on, and its level."""

    name: str
    power: SpeakerPower
    volume: int | None
    protected: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class SpeakerLine:
    """One box as the page lists it; a protected box is listed and offered no button."""

    device_id: str
    name: str
    state: SpeakerState
    power: SpeakerPower
    volume: int | None
    protected: bool


@dataclass(frozen=True, slots=True)
class NowOn:
    """What the house is on: the number dialled, its name, and for a library station its id and shelf."""

    number: str | None
    name: str | None
    station: str | None
    shelf: Shelf | None


@dataclass(frozen=True, slots=True)
class PageStatus:
    """The page's heartbeat: the library's state, the house switch, what plays, the boxes and the volume.

    ``volume`` is the mean of the speakers in multiroom, None while none of them has reported a
    level. ``volume_step`` is how far the page's volume buttons move the house. ``play_bound_s`` is
    the longest a play or a step may go unanswered: it follows the settings of the library, so the
    page is told it and does not guess when to stop waiting.
    """

    library: LibraryStatus | None
    house_on: bool
    paused: bool
    now: NowOn
    speakers: tuple[SpeakerLine, ...]
    volume: int | None
    volume_step: int
    play_bound_s: float


class PlayOutcome(StrEnum):
    """What came of a number, or a step, somebody asked the house for."""

    PLAYING = "playing"
    """Booked, and a speaker is in multiroom or on its way in."""
    WAITING = "waiting"
    """Booked, and nobody hears it yet: no speaker is on, or another program holds a port the zone needs."""
    STEPPED = "stepped"
    """The next or previous file of the MPD channel the house is on; the channel is the same."""
    NOWHERE = "nowhere"
    """Nothing to step to: an empty list, one station or channel in it, or one entry in the MPD channel."""
    NOBODY = "nobody"
    """No speaker is in multiroom to hear a step inside the MPD channel the house is on; nothing changed."""
    NOT_READY = "not_ready"
    """MPD does not answer, is busy, or holds no channel or another one than the one stepped, so there
    is nothing to step inside; nothing changed."""
    NO_AUDIO = "no_audio"
    """Neither the station nor the next of its shelf gave audio; nothing changed."""
    OVERTAKEN = "overtaken"
    """A later number came first; nothing changed."""
    SWITCHED_OFF = "switched_off"
    """The house is switched off; nothing changed."""
    STOPPED = "stopped"
    """The page paused the house, or switched every speaker in multiroom off, after this was asked; nothing changed."""
    STILL_ASKING = "still_asking"
    """No result yet. The asking goes on, and books the station when it answers."""


class WaitReason(StrEnum):
    """Why a booked number is ``WAITING``: what has to happen before somebody hears it."""

    NO_SPEAKER = "no_speaker"
    """No speaker is on (or every one is on its way out): it plays as soon as one is switched on."""
    NOT_IN_MULTIROOM = "not_in_multiroom"
    """A speaker is on, and none is in multiroom: it plays as soon as one is brought in."""
    ZONE_PORT_HELD = "zone_port_held"
    """Another program holds a port the zone needs, so there is no zone, whoever is on.

    It says nothing of the speakers: the port has to be freed first, and somebody on in multiroom
    still has to be there then.
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class PlayAnswer:
    """What came of it, and the station it is about.

    ``number`` is the one the house is on now when something was booked (a library station's own
    number, the fallback's included), and the one asked for when nothing was; empty when the house
    is on nothing. ``instead`` says that another station than the one asked for was booked, and
    ``switched_on`` that the house was off and this turned it on. ``waiting_for`` says why nobody
    hears it yet: always for a ``WAITING`` answer, and for no other.
    """

    outcome: PlayOutcome
    number: str
    name: str | None
    instead: bool = False
    switched_on: bool = False
    waiting_for: WaitReason | None = None

    def __post_init__(self) -> None:
        if self.outcome is PlayOutcome.WAITING and self.waiting_for is None:
            message = "a waiting answer says why it waits"
            raise ValueError(message)
        if self.outcome is not PlayOutcome.WAITING and self.waiting_for is not None:
            message = f"only a waiting answer says why it waits, not a {self.outcome.value!r} one"
            raise ValueError(message)


def speaker_lines(
    boxes: Mapping[str, BoxReading], *, joined: Collection[str], out_of_multiroom: Collection[str]
) -> tuple[SpeakerLine, ...]:
    """Every known box by name: in the zone, switched out of multiroom by a person, or neither."""

    def state(device_id: str) -> SpeakerState:
        if device_id in joined:
            return SpeakerState.IN_MULTIROOM
        if device_id in out_of_multiroom:
            return SpeakerState.ON_ITS_OWN
        return SpeakerState.NOT_IN_MULTIROOM

    lines = (
        SpeakerLine(
            device_id=device_id,
            name=box.name,
            state=state(device_id),
            power=box.power,
            volume=box.volume,
            protected=box.protected,
        )
        for device_id, box in boxes.items()
    )
    return tuple(sorted(lines, key=lambda line: line.name.casefold()))
