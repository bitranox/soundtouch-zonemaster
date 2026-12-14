"""The curator's rules: which station enters the library, on which shelves, and when it leaves.

Pure: no I/O, no network, no clock. The curator (``curate_stations.py``) reads radio-browser,
checks streams and writes files; every judgement it makes on the way - which codec counts, which
floor a station must clear, which style shelves it belongs on, which of two copies of one programme
stays, when a failing station is retired, when a night retires too many to trust - is a function
here, so each rule is tested without a network or a disk.

What a line of the data repo holds is not decided here: ``StationRecord`` and ``StyleTable`` live
in the package (``soundtouch_zonemaster.adapters.files.station_line``), because the house's
updater parses the same format and the two must not drift.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, ConfigDict, Field

from soundtouch_zonemaster.adapters.files.station_line import (
    CountryCode,
    StationId,
    StationName,
    StationRecord,
    StreamAddress,
    StyleTable,
    WebAddress,
)
from soundtouch_zonemaster.domain.enums import Codec
from soundtouch_zonemaster.domain.library import MAX_VOTES

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "Candidate",
    "NightReason",
    "VoteRewrite",
    "dedupe_key",
    "keep_better",
    "match_styles",
    "meets_bitrate",
    "on_world_shelves",
    "qualifies",
    "retire_due",
    "safety_stop",
    "source_codec",
    "split_tags",
]


class NightReason(StrEnum):
    """Every word a night records about a station: the check's verdict, a filter's, or its absence.

    One closed vocabulary, so the history, the check, the screen and the envelope's counters cannot
    spell one reason two ways. ``OK`` is the only pass; the history derives its pass flag from it.
    """

    OK = "ok"
    REFUSED = "refused"
    """No connection: refused, reset, unresolvable, or a bad address."""
    TIMEOUT = "timeout"
    HTTP_STATUS = "http_status"
    PROTOCOL = "protocol_error"
    """The server answered something httpx cannot read as HTTP, such as ``ICY 200 OK``."""
    ENDED = "ended"
    """The stream ended before the bytes were read, though it held audio: a file, not a station."""
    NOT_AUDIO = "not_audio"
    MALFORMED = "malformed"
    """A radio-browser row this curator cannot read, or whose values break the line's rules."""
    HLS = "hls"
    CODEC = "codec"
    BITRATE = "bitrate"
    VOTES = "votes"
    COUNTRY = "country"
    REPEAT = "repeat"
    """The same station twice in one night: radio-browser's vote order shifts while it is paged."""
    PRIVATE_ADDRESS = "private_address"
    """The station's address names a host the house must not be sent to (a private or local one)."""
    INVALID_HOST = "invalid_host"
    """The station's address names a host no resolver can ask for: an empty DNS label, one over 63, a name over 253."""
    UNEXPECTED = "unexpected"
    """The station's check raised an error no rule of the check foresees; the night's log names its type.

    A failure like any other for this station, so the night goes on; each one is a defect of the
    check or of a library under it, to be found from the log line and fixed at its root.
    """
    NOT_IN_SOURCE = "not_in_source"
    """A station from last night that radio-browser did not offer tonight."""


class Candidate(BaseModel):
    """A radio-browser station that passed the floors and is about to be checked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: StationId
    name: StationName
    url: StreamAddress
    claimed_codec: Codec
    bitrate: int = Field(ge=0, le=10_000)
    country: CountryCode
    tags: tuple[str, ...]
    votes: int = Field(ge=0, le=MAX_VOTES)
    """Bounded as the line it becomes is, so a count the house could not store is dropped as malformed."""
    homepage: WebAddress = ""
    favicon: WebAddress = ""


_SOURCE_CODECS: Final = {"MP3": Codec.MP3, "AAC": Codec.AAC, "AAC+": Codec.AAC}
"""radio-browser's codec words the house can play. AAC+ is HE-AAC in ADTS, which the master serves."""


def source_codec(raw: str) -> Codec | None:
    """The codec radio-browser claims, if it is one the house plays; None for OGG, UNKNOWN and the rest."""
    return _SOURCE_CODECS.get(raw.strip().upper())


def split_tags(raw: str) -> tuple[str, ...]:
    """radio-browser's comma-separated ``tags`` as casefolded, stripped, non-empty words."""
    return tuple(word for word in (part.strip().casefold() for part in raw.split(",")) if word)


@lru_cache(maxsize=1024)
def _word_pattern(keyword: str) -> re.Pattern[str]:
    # A keyword is a whole word or phrase: "rock" must not match "rockabilly", and a keyword that
    # ends in a symbol ("r&b") must still match, which a plain \b would not guarantee.
    return re.compile(rf"(?<!\w){re.escape(keyword)}(?!\w)")


def match_styles(tags: Iterable[str], name: str, table: StyleTable) -> tuple[str, ...]:
    """The slots whose tags meet the station's tags, or whose keywords stand as words in its name."""
    have = frozenset(tags)
    folded = name.casefold()
    return tuple(
        slot
        for slot, style in table.filled()
        if have.intersection(style.tags) or any(_word_pattern(kw).search(folded) for kw in style.keywords)
    )


def qualifies(votes: int, *, country_floor: int) -> bool:
    """Whether a station enters the library at all: its own country's shelves need this many votes."""
    return votes >= country_floor


def on_world_shelves(votes: int, *, world_floor: int) -> bool:
    """Whether a station may stand on shelves outside its own country."""
    return votes >= world_floor


@dataclass(frozen=True, slots=True)
class VoteRewrite:
    """When tonight's votes alone rewrite a station's line: on a big move, never on the nightly drift.

    A big move crosses ``world_floor`` or ``country_floor`` in either direction (the line then puts the
    station on, or takes it off, a shelf), or moves by at least ``min_percent`` of the line's votes
    AND by at least ``min_votes`` votes. Both are measured against the votes the line holds, so a
    station drifting a little each night is rewritten once the drift adds up, not never.
    """

    world_floor: int
    country_floor: int
    min_percent: int
    """A whole percent, so the comparison below stays in integers and is exact at the boundary."""
    min_votes: int

    def rewrites(self, stored: int, tonight: int) -> bool:
        """Whether a line holding ``stored`` votes is rewritten for ``tonight``'s votes alone."""
        if any((stored >= floor) != (tonight >= floor) for floor in (self.world_floor, self.country_floor)):
            return True
        moved = abs(tonight - stored)
        return moved >= self.min_votes and moved * 100 >= self.min_percent * stored


def meets_bitrate(codec: Codec, bitrate_kbps: int, *, mp3_floor_kbps: int, aac_floor_kbps: int) -> bool:
    """Whether the bitrate clears its codec's floor. radio-browser's 0 means unknown, and fails."""
    floor = mp3_floor_kbps if codec is Codec.MP3 else aac_floor_kbps
    return bitrate_kbps >= floor


_QUALITY_WORDS: Final = re.compile(
    r"(?<!\w)(?:hq|hd|lq|high quality|low quality|mp3|aac|aacplus|\d{2,3}\s?k(?:bps)?)(?!\w)"
)
"""Words that name a STREAM rather than a programme: "ORF FM4 HQ" and "ORF FM4" are one programme."""


def dedupe_key(name: str) -> str:
    """A programme's name with stream-quality words and punctuation removed, for spotting copies.

    Empty when nothing but quality words is left; such a station is never merged with another.
    """
    stripped = _QUALITY_WORDS.sub(" ", name.casefold())
    return " ".join(re.findall(r"\w+", stripped))


def keep_better(a: StationRecord, b: StationRecord) -> StationRecord:
    """Of two copies of one programme, the one that stays: higher bitrate, then more votes, then the lower id."""
    return min(a, b, key=lambda r: (-r.bitrate, -r.votes, r.id))


def retire_due(consecutive_failures: int, *, nights: int) -> bool:
    """Whether a station has failed enough nights in a row to be retired."""
    return consecutive_failures >= nights


def safety_stop(*, retiring: int, active_before: int, max_fraction: float) -> bool:
    """Whether a night retires MORE than ``max_fraction`` of the stations active before it.

    A night like that says more about the night (a mirror answering garbage, the network down at
    the checker) than about the stations, so it publishes nothing. Exactly the fraction is allowed:
    the comparison divides rather than multiplies, because ``retiring / active_before`` and the
    configured fraction are both the double nearest the same ratio when they are equal, while
    ``max_fraction * active_before`` can land a rounding step above or below the count.
    """
    return active_before > 0 and retiring / active_before > max_fraction
