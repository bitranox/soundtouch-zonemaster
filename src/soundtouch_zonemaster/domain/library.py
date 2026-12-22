"""The station library's numbers, its shelves and their order: what a library number MEANS.

A library number is a prefix, a shelf key and a rank. The prefix says which kind of shelf: ``2``
a style shelf (its key is the style's slot in ``styles.json``) and ``3`` a country shelf (its key
is the number this house gave that country). The key is two digits ``11`` to ``66``. The rank
counts in the same bijective base 6 the house list counts in (``domain/channellist.py``), so every
library number is one a person can press: rank 1 to 6 is a SHORT rank, the shelf's current top six
active stations, worked out when it is dialled; rank 7 and above is a station's PERMANENT number on
that shelf, given once when the station first stood there and never changed or reused.

So ``2111`` is the current #1 of style slot 11, and ``21111`` the first permanent number ever
given on that shelf. A library number is therefore four or more digits long, and every shorter
one, ``21`` and ``211`` included, is a house number (``domain/channellist.py``): the dial tells
``21`` from ``2111`` by the pause after the last digit, so a library number is dialled without a
pause between its digits.

Nothing here reads the library: the station rows, the permanent numbers and the order they are
read in are the house store's (``adapters/files/house_library.py``), which asks these functions
what the rules are.
"""

import re
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from .channellist import DIGITS, ladder_index, nth_number, reserved_for_the_library

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "FIRST_PERMANENT_RANK",
    "MAX_BAD_FRACTION",
    "MAX_NUMBER_DIGITS",
    "MAX_RANK_INDEX",
    "MAX_VOTES",
    "SHELF_KEYS",
    "SHORT_RANKS",
    "UNPACK_RATIO",
    "CountryNumber",
    "LibraryDeadlines",
    "LibraryNumber",
    "LibraryPick",
    "LibraryReport",
    "LibraryStation",
    "LibraryStatus",
    "PickReason",
    "Shelf",
    "ShelfKind",
    "ShelfOrder",
    "StationStatus",
    "country_numbering",
    "fallback_direction",
    "house_countries_without_number",
    "is_country_code",
    "is_library_number",
    "is_repo_name",
    "is_short_rank",
    "is_stale",
    "library_number_text",
    "on_style_shelf",
    "parse_library_number",
    "printable_station_name",
    "reserved_for_the_library",
    "seconds_until_minute",
    "shelf_sort_key",
    "stored_station_name",
    "update_minute_for",
]

SHELF_KEYS: Final = tuple(f"{row}{column}" for row in DIGITS for column in DIGITS)
"""The 36 shelf keys ``11`` to ``66``, in dialling order: style slots and country numbers alike."""

_REPO_NAME: Final = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_COUNTRY_CODE: Final = re.compile(r"[A-Z]{2}")

SHORT_RANKS: Final = 6
"""Ranks 1 to 6 play the shelf's current top six: one digit, a preset key each."""

FIRST_PERMANENT_RANK: Final = SHORT_RANKS + 1
"""The first permanent rank, ``11`` written out: every permanent number has two or more rank digits."""

_KEY_DIGITS: Final = 2

MAX_RANK_INDEX: Final = 2**31 - 1
"""The highest rank a library number can name: what the house store's ``rank_index`` column holds.

That column is a 32-bit integer on PostgreSQL (64-bit on SQLite), so the narrower one bounds both.
Every rank the store can hold parses; a number past it is no channel rather than a value the
database refuses in the middle of a lookup. Ranks are given one at a time from 7, so no shelf
comes near it."""

_MAX_RANK_DIGITS: Final = len(nth_number(MAX_RANK_INDEX))
"""How many rank digits :data:`MAX_RANK_INDEX` takes on the ladder: a longer rank is past it unread."""

MAX_NUMBER_DIGITS: Final = 1 + _KEY_DIGITS + _MAX_RANK_DIGITS
"""The longest number anything can have: kind, key and the longest rank. A house number is shorter."""

MAX_BAD_FRACTION: Final = 0.01
"""The share of an archive's lines that may fail to read as a station before the update is refused.

A fixed bound rather than a setting: the curator writes every line itself, so a few unreadable
ones are a release that predates a field and more than this is a damaged archive."""

UNPACK_RATIO: Final = 16
"""How many times its own download cap an archive may unpack to, so the two caps move together.

``library.max_archive_mb`` caps the download, and this many times that caps what the archive may
unpack to: a gzip bomb under the download cap would otherwise hold the store's thread for minutes.
The data repo's archive unpacked to about 4.3 times its compressed size when this was set (2.27 MB
to 9.8 MB), so the default 50 MiB allows 800 MiB, more than the fixed 512 MiB it replaced; and
raising the setting for a grown library raises both caps, as its config text says it does."""

MAX_VOTES: Final = 2**31 - 1
"""The most votes a station line, and a floor compared with them, may carry.

The house store keeps votes in a 32-bit integer column on PostgreSQL (64-bit on SQLite), so the
narrower one bounds both: a line past it is a bad line of the data repo, and a floor past it is a
setting refused by name, rather than a value the database refuses in the middle of an update."""

_CONTROL_RUN: Final = re.compile(r" *[\x00-\x1f\x7f-\x9f\u2028\u2029][ \x00-\x1f\x7f-\x9f\u2028\u2029]*")
"""Control characters (Unicode ``Cc``: C0, DEL and C1) and the two Unicode line separators, with the
spaces around them."""

_MINUTES_A_DAY: Final = 24 * 60
_A_DAY: Final = timedelta(days=1)


class ShelfKind(StrEnum):
    """Which kind of shelf a library number names. The value IS the number's first digit."""

    STYLE = "2"
    COUNTRY = "3"


class StationStatus(StrEnum):
    """A library station is never removed: it is active, or retired and kept for its numbers."""

    ACTIVE = "active"
    RETIRED = "retired"


class PickReason(StrEnum):
    """Why a dialled number resolved to the station it did, for the log line and ``library show``."""

    EXACT = "exact"
    """A permanent number of an active station that stands on that shelf now."""
    SHORT = "short"
    """A short rank: the shelf's current #1 to #6."""
    RETIRED_TO_TOP = "retired_to_top"
    """A permanent number of a retired station: it plays the shelf's current #1 instead."""
    OFF_SHELF = "off_shelf"
    """A permanent number of an active station that no longer stands on that shelf: it plays anyway."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Shelf:
    """One shelf: its kind and its two-digit key."""

    kind: ShelfKind
    key: str

    def __post_init__(self) -> None:
        if self.key not in SHELF_KEYS:
            message = f"not a shelf key (two digits 1 to 6): {self.key!r}"
            raise ValueError(message)


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryNumber:
    """A library number taken apart: the shelf, and the rank on it (1 to 6 short, 7 on permanent)."""

    shelf: Shelf
    rank_index: int

    def __post_init__(self) -> None:
        if self.rank_index < 1:
            message = f"a rank counts from 1, not {self.rank_index}"
            raise ValueError(message)


def library_number_text(shelf: Shelf, rank_index: int) -> str:
    """The number a person dials for ``rank_index`` on ``shelf``. The inverse of :func:`parse_library_number`."""
    return f"{shelf.kind.value}{shelf.key}{nth_number(rank_index)}"


def fallback_direction(steps: int) -> int:
    """Which way along its shelf a station that gives no audio is passed over: -1 back, +1 on.

    The way the step went that led to it (user decision, backlog rank 267): a previous goes on
    backwards, so a silent station can be stepped back past; a next, and a dialled number, which
    has no direction of its own, go forwards.
    """
    return -1 if steps < 0 else 1


def is_library_number(number: str) -> bool:
    """Whether ``number`` is written as a library number: reserved, a shelf key, then a rank.

    Every reserved number is long enough to carry a rank after its two key digits, because the
    house list keeps every shorter one, so this is the reservation itself under the name this
    module reads. Says nothing of whether the rank is one the store can hold: a number past
    :data:`MAX_RANK_INDEX` is still written as one, and names no channel.
    """
    return reserved_for_the_library(number)


def parse_library_number(number: str) -> LibraryNumber | None:
    """The shelf and rank ``number`` names, or ``None`` when it names none.

    ``None`` for anything that is not reserved for the library (``21`` and ``211`` are house
    numbers) and for a rank past :data:`MAX_RANK_INDEX`: both are "no such library channel".
    The rank's length is checked before
    its value, so a number of any length costs no more than one of :data:`_MAX_RANK_DIGITS`.
    """
    if not is_library_number(number):
        return None
    key, rank = number[1 : 1 + _KEY_DIGITS], number[1 + _KEY_DIGITS :]
    if len(rank) > _MAX_RANK_DIGITS:
        return None
    rank_index = ladder_index(rank)
    if rank_index > MAX_RANK_INDEX:
        return None
    return LibraryNumber(shelf=Shelf(kind=ShelfKind(number[0]), key=key), rank_index=rank_index)


def is_short_rank(number: LibraryNumber) -> bool:
    """Whether ``number`` is one of the shelf's current top six rather than a station's own number."""
    return number.rank_index <= SHORT_RANKS


def is_repo_name(text: str) -> bool:
    """Whether ``text`` is a GitHub repository written ``owner/name``.

    Neither part may start with a dot, so ``..`` can never reach the path of a URL built from it.
    """
    return _REPO_NAME.fullmatch(text) is not None


def is_country_code(text: str) -> bool:
    """Whether ``text`` is written the way a station line writes its country: two capital letters."""
    return _COUNTRY_CODE.fullmatch(text) is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class ShelfOrder:
    """Which stations stand on a style shelf, and in what order: the house's own countries first.

    ``house_countries`` are ISO codes in the house's order of preference. A station of one of them
    stands on a style shelf from ``country_floor`` votes; any other station needs ``world_floor``.
    """

    house_countries: tuple[str, ...]
    world_floor: int
    country_floor: int


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryDeadlines:
    """How long each ask of the data repo may take as a whole, in seconds, before it is given up.

    ``latest_s`` bounds the ask for the newest commit, ``download_s`` the whole archive download.
    Both are settings (``library.latest_deadline_s``, ``library.download_deadline_s``); a stall
    ends at its deadline rather than never.
    """

    latest_s: float
    download_s: float


def on_style_shelf(*, votes: int, country: str, order: ShelfOrder) -> bool:
    """Whether a station with ``votes`` from ``country`` stands on a style shelf in this house."""
    floor = order.country_floor if country in order.house_countries else order.world_floor
    return votes >= floor


def shelf_sort_key(*, country: str, votes: int, station_id: str, order: ShelfOrder) -> tuple[int, int, str]:
    """The order of a shelf: own countries before the rest of the world, each part by votes, then by id.

    The id breaks a tie so the order is total: two stations with the same votes would otherwise
    swap places between two reads, and a short rank would play one or the other.
    """
    return (0 if country in order.house_countries else 1, -votes, station_id)


def country_numbering(
    counts: Iterable[tuple[str, int]], *, house_countries: tuple[str, ...], given: Mapping[str, str]
) -> dict[str, str]:
    """Every country's shelf key in this house: the ones already given, and the free keys handed out.

    A given number is kept whatever happens to its country's count, and its key is never handed to
    another country. The free keys go, in order, first to the house's own countries that have
    stations (in ``house_countries`` order), then to the rest by station count, largest first, the
    code breaking a tie. There are 36 keys, so a country past them gets none: its stations still
    stand on the style shelves, and a later update gives it one only if a key is still free.
    """
    numbered = dict(given)
    present = {country: count for country, count in counts if country not in numbered}
    rank = {country: place for place, country in enumerate(house_countries)}
    waiting = sorted(
        present,
        key=lambda country: (0, rank[country], 0, country) if country in rank else (1, 0, -present[country], country),
    )
    taken = set(numbered.values())
    free = [key for key in SHELF_KEYS if key not in taken]
    numbered.update(zip(waiting, free, strict=False))
    return numbered


def house_countries_without_number(
    numbering: Mapping[str, str], *, house_countries: tuple[str, ...]
) -> tuple[str, ...]:
    """The house's own countries ``numbering`` gives no country number, in ``house_countries`` order.

    ``numbering`` is the whole of what :func:`country_numbering` returned, so the names follow from
    the numbers the house holds and never disagree with them. A country is left out for one of two
    reasons, and nothing else says so for either: it has no station in the library (a typo such as
    ``XX``, ``UK`` where the data says ``GB``, or no station tonight), or all 36 keys were already
    given when it first had one (listed after the first update, or with no station that night).
    Its stations still stand on the style shelves; it has no country shelf.
    """
    return tuple(country for country in house_countries if country not in numbering)


def printable_station_name(text: str) -> str:
    """``text`` with every run of control characters as one space, and none at the ends such a run made.

    A station's name is printed in the service's log and on a terminal, where an escape sequence would
    act on the terminal and a newline would forge a log line. A name without a control character is
    returned exactly as written; one of nothing else comes back empty, and the caller decides what
    that means: a bad line to the reader of the data repo, :func:`stored_station_name` to a stored row.
    """
    if _CONTROL_RUN.search(text) is None:
        return text
    return _CONTROL_RUN.sub(" ", text).strip(" ")


def stored_station_name(text: str, *, station_id: str) -> str:
    """The name a stored station row is shown and logged by, whatever the row holds.

    A database can hold names written before the reader of the data repo mended them, and only a new
    commit of that repo replaces the rows. A name of nothing but control characters is shown as the
    station's id: it still says which station is meant, in every language the page has, and an empty
    one would read as a favourite whose station has left the library.
    """
    return printable_station_name(text) or station_id


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryStation:
    """What the house needs of one library station to play it and to say what it played."""

    id: str
    name: str
    url: str
    country: str
    status: StationStatus


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryPick:
    """What a dialled library number resolved to, at the moment it was dialled.

    ``permanent`` is the station's own number on ``shelf``: what the house says it is playing, and
    what tells two picks apart when the same station was reached by a short rank and by its number.
    """

    dialled: str
    shelf: Shelf
    station: LibraryStation
    permanent: str
    why: PickReason


@dataclass(frozen=True, slots=True, kw_only=True)
class CountryNumber:
    """The shelf key this house gave a country, for good: its country shelf's numbers start ``3<key>``."""

    country: str
    key: str

    def text(self) -> str:
        """``AT=311``: the country and the three digits every number on its shelf starts with."""
        return f"{self.country}={ShelfKind.COUNTRY.value}{self.key}"


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryReport:
    """What one update of the library did: which commit, how many lines, and how long it took.

    ``new_countries`` are the country numbers this update gave, in key order; they are never
    given again or changed, so the update giving one is the one that decides it.
    ``house_countries_without_number`` are the configured house countries left without a country
    number after this update (:func:`house_countries_without_number`).
    """

    sha: str
    stations: int
    bad_lines: int
    skipped_members: int
    numbers_given: int
    new_countries: tuple[CountryNumber, ...]
    house_countries_without_number: tuple[str, ...]
    seconds: float

    @property
    def countries_given(self) -> int:
        """How many countries this update gave a number."""
        return len(self.new_countries)


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryStatus:
    """The library the house holds now: the commit it came from and when it was loaded."""

    sha: str
    loaded_at: datetime | None
    """When it was loaded, read once from the store's ISO 8601 text; ``None`` when that text is no
    time with a zone (damaged), which every reader takes as due for an update."""
    stations: int
    bad_lines: int
    seconds: float


def update_minute_for(device_id: str) -> int:
    """The minute of the day (0 to 1439) this house updates its library at, derived from its device id.

    Houses share one data repo; deriving the minute spreads them over the day rather than having
    every house ask in the same minute. CRC-32 because it is stable across Python runs, which
    ``hash()`` of a str is not. Case is folded: a device id is the same id in either case.
    """
    return zlib.crc32(device_id.upper().encode("ascii", "replace")) % _MINUTES_A_DAY


def seconds_until_minute(now: datetime, minute: int) -> float:
    """Seconds from ``now`` to the next time the wall clock reads ``minute`` (of the day), never 0.

    Counted in ``now``'s own offset, so on a day the offset changes the update runs an hour off
    once; it runs once a day either way, which is all that is asked of it.
    """
    due = now.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    if due <= now:
        due += _A_DAY
    return (due - now).total_seconds()


def is_stale(loaded_at: datetime | None, *, now: datetime) -> bool:
    """Whether a library loaded at ``loaded_at`` is due for an update at ``now``.

    Due once a day old, and also when its time cannot be believed: no time at all (``None``, what
    the store reads damaged text as), or a time after ``now`` (a clock that ran ahead when it was
    written). Either way the cost of being wrong is one more update, while the other answer would
    keep the house on a library for ever.
    """
    if loaded_at is None:
        return True
    return not timedelta(0) <= now - loaded_at < _A_DAY
