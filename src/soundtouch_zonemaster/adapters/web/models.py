"""The page's requests, parsed at the edge, and its answers as JSON.

Every value from a request is a short, closed shape (a shelf kind, a shelf key, a country code, a
station id), so each is checked as a raw string against an explicit pattern before it becomes a
domain record; nothing a request says reaches the store as free text except the search query,
which is length-capped and folded first.
"""

import re
from typing import TYPE_CHECKING, Final

from ...domain.browse import MAX_AFTER, ShelfFilter
from ...domain.favourites import Favourite
from ...domain.library import SHELF_KEYS, Shelf, ShelfKind

if TYPE_CHECKING:
    from datetime import datetime

    from ...domain.browse import Facet, PageStatus, SearchHit, ShelfPage, ShelfRow, ShelfSummary
    from ...domain.channellist import Channel
    from ...domain.favourites import FavouriteRow
    from ...domain.library import LibraryStation

__all__ = ["RefusedError", "after_or_refuse", "favourite_or_refuse", "only_or_refuse", "shelf_or_refuse"]

_KINDS: Final = {"style": ShelfKind.STYLE, "country": ShelfKind.COUNTRY}
_KIND_NAMES: Final = {kind: name for name, kind in _KINDS.items()}
_MAX_AGE_S: Final = 2**31 - 1
"""Larger than any library's age; a ``loaded_at`` decades off still answers an int the page can show."""
_STATION_ID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_AFTER: Final = re.compile(r"[0-9]{1,6}")
_COUNTRY: Final = re.compile(r"[A-Z]{2}")


class RefusedError(ValueError):
    """A request value the page never sends; answered 400 ``refused``."""


def shelf_or_refuse(kind: str, key: str) -> Shelf:
    if kind not in _KINDS or key not in SHELF_KEYS:
        raise RefusedError(kind)
    return Shelf(kind=_KINDS[kind], key=key)


def only_or_refuse(shelf: Shelf, only: str | None) -> ShelfFilter:
    if only is None or only == "":
        return ShelfFilter()
    if shelf.kind is ShelfKind.STYLE and _COUNTRY.fullmatch(only):
        return ShelfFilter(country=only)
    if shelf.kind is ShelfKind.COUNTRY and only in SHELF_KEYS:
        return ShelfFilter(style=only)
    raise RefusedError(only)


def after_or_refuse(after: str | None) -> int:
    if after is None or after == "":
        return 0
    if not _AFTER.fullmatch(after) or int(after) > MAX_AFTER:
        raise RefusedError(after)
    return int(after)


def favourite_or_refuse(station: str, kind: str, key: str) -> Favourite:
    if not _STATION_ID.fullmatch(station):
        raise RefusedError(station)
    return Favourite(station=station, shelf=shelf_or_refuse(kind, key))


def station_json(station: LibraryStation) -> dict[str, str]:
    return {"station": station.id, "name": station.name, "country": station.country}


def row_json(row: ShelfRow) -> dict[str, object]:
    return {"number": row.number, "short": row.short, **station_json(row.station)}


def facet_json(facet: Facet) -> dict[str, object]:
    return {"value": facet.value, "stations": facet.stations}


def summary_json(summary: ShelfSummary) -> dict[str, object]:
    return {**shelf_json(summary.shelf), "number": summary.number, "name": summary.name, "stations": summary.stations}


def page_json(page: ShelfPage) -> dict[str, object]:
    return {
        "shelf": summary_json(page.summary),
        "only": page.only.country or page.only.style,
        "total": page.total,
        "facets": [facet_json(facet) for facet in page.facets],
        "rows": [row_json(row) for row in page.rows],
        "next_after": page.next_after,
    }


def shelf_json(shelf: Shelf) -> dict[str, str]:
    """A shelf as the page names it everywhere, and as its favourite URL takes it: kind word and key."""
    return {"kind": _KIND_NAMES[shelf.kind], "key": shelf.key}


def hit_json(hit: SearchHit) -> dict[str, object]:
    return {"number": hit.number, "shelf": shelf_json(hit.shelf), **station_json(hit.station)}


def favourite_json(row: FavouriteRow) -> dict[str, object]:
    return {
        "station": row.favourite.station,
        "shelf": shelf_json(row.favourite.shelf),
        "number": row.number,
        "name": row.name,
        "active": row.active,
    }


def channel_json(channel: Channel) -> dict[str, object]:
    return {"number": channel.number, "name": channel.name, "kind": channel.kind.value}


def age_s(loaded_at: datetime | None, *, now: datetime) -> int | None:
    """Whole seconds since ``loaded_at``, 0 to ``_MAX_AGE_S``; None when the load time is unknown.

    Clamped rather than refused: a clock set back answers 0, never a negative age the page would
    print as "in the future".
    """
    if loaded_at is None:
        return None
    return max(0, min(int((now - loaded_at).total_seconds()), _MAX_AGE_S))


def status_json(status: PageStatus, *, languages: tuple[str, ...], now: datetime) -> dict[str, object]:
    library = status.library
    playing = status.now
    return {
        "library": None
        if library is None
        else {
            "sha": library.sha[:12],
            "loaded_at": None if library.loaded_at is None else library.loaded_at.isoformat(),
            "age_s": age_s(library.loaded_at, now=now),
            "stations": library.stations,
        },
        "house_on": status.house_on,
        "now": {
            "number": playing.number,
            "name": playing.name,
            "station": playing.station,
            "shelf": None if playing.shelf is None else shelf_json(playing.shelf),
        },
        "speakers": [{"name": line.name, "state": line.state.value} for line in status.speakers],
        "volume": status.volume,
        "volume_step": status.volume_step,
        "languages": list(languages),
    }
