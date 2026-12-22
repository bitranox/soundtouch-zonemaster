"""The page's requests, parsed at the edge, and its answers as JSON.

Every value from a request is a short, closed shape (a shelf kind, a shelf key, a country code, a
station id), so each is checked as a raw string against an explicit pattern before it becomes a
domain record; nothing a request says reaches the store as free text except the search query,
which is length-capped and folded first.

A request that carries a body is one JSON object with exactly one key, read by a strict model: text
is no number, ``true`` is no 1, and a key the page never sends is refused rather than ignored.
"""

import re
from typing import TYPE_CHECKING, Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from ...__init__conf__ import version
from ...domain.browse import MAX_AFTER, ShelfFilter, SpeakerMode, SpeakerRefusal, SpeakerRefusedError
from ...domain.device_id import normalized_device_id
from ...domain.favourites import Favourite
from ...domain.housevolume import MAX_PAGE_STEP
from ...domain.library import MAX_NUMBER_DIGITS, SHELF_KEYS, Shelf, ShelfKind
from ...domain.preferences import PreferenceName, plain_value

if TYPE_CHECKING:
    from datetime import datetime

    from ...domain.browse import Facet, PageStatus, PlayAnswer, SearchHit, ShelfPage, ShelfRow, ShelfSummary
    from ...domain.channellist import Channel
    from ...domain.favourites import FavouriteRow
    from ...domain.housesettings import HouseSettings
    from ...domain.library import LibraryStation

__all__ = [
    "EmptyBody",
    "ModeBody",
    "PlayBody",
    "RefusedError",
    "SettingBody",
    "StepBody",
    "SwitchBody",
    "VolumeBody",
    "after_or_refuse",
    "body_or_refuse",
    "device_id_or_refuse",
    "favourite_or_refuse",
    "only_or_refuse",
    "setting_name_or_refuse",
    "shelf_or_refuse",
]

_KINDS: Final = {"style": ShelfKind.STYLE, "country": ShelfKind.COUNTRY}
_KIND_NAMES: Final = {kind: name for name, kind in _KINDS.items()}
_MAX_AGE_S: Final = 2**31 - 1
"""Larger than any library's age; a ``loaded_at`` decades off still answers an int the page can show."""
_STATION_ID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_AFTER: Final = re.compile(r"[0-9]{1,6}")
_COUNTRY: Final = re.compile(r"[A-Z]{2}")


class RefusedError(ValueError):
    """A request value the page never sends; answered 400 ``refused``."""


def _not_zero(steps: int) -> int:
    if steps == 0:
        message = "a step of 0 moves nothing"
        raise ValueError(message)
    return steps


class _Body(BaseModel):
    """One JSON object, its values of exactly the declared types and nothing beside them."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class PlayBody(_Body):
    """``{"number": "2111"}``: any number a station or channel can have, as the digits it is dialled by."""

    number: str = Field(pattern=rf"^[0-9]{{1,{MAX_NUMBER_DIGITS}}}$")


class StepBody(_Body):
    """``{"steps": 1}`` for next, ``{"steps": -1}`` for previous."""

    # An int with bounds rather than Literal[1, -1]: that takes ``true`` and ``1.0`` even when strict.
    steps: Annotated[int, Field(ge=-1, le=1), AfterValidator(_not_zero)]


class EmptyBody(_Body):
    """``{}``: a request that carries nothing but its route."""


class SwitchBody(_Body):
    """``{"on": true}`` or ``{"on": false}``."""

    on: bool


class ModeBody(_Body):
    """``{"mode": "multiroom"}`` or ``{"mode": "alone"}``."""

    mode: SpeakerMode


class SettingBody(_Body):
    """``{"value": 45}``, or ``{"value": ["AABBCC0000A5"]}`` for the consoles.

    Only the shape is held here; whether a preference can hold it is the domain's to say.
    """

    value: Annotated[float, Field(allow_inf_nan=False)] | list[str]


class VolumeBody(_Body):
    """``{"step": 2}``: how far every speaker in multiroom moves, up or down."""

    step: Annotated[int, Field(ge=-MAX_PAGE_STEP, le=MAX_PAGE_STEP), AfterValidator(_not_zero)]


def body_or_refuse[Body: _Body](model: type[Body], raw: bytes) -> Body:
    """``raw`` as one of the bodies above; ``RefusedError``, naming nothing it said, for anything else."""
    try:
        return model.model_validate_json(raw)
    except ValidationError:
        raise RefusedError(model.__name__) from None


def device_id_or_refuse(raw: str) -> str:
    """A speaker's id from the path, upper case; ``SpeakerRefusedError`` (404) for one no speaker can have."""
    device_id = normalized_device_id(raw)
    if device_id is None:
        raise SpeakerRefusedError(SpeakerRefusal.NO_SUCH_SPEAKER, raw)
    return device_id


def setting_name_or_refuse(raw: str) -> PreferenceName:
    try:
        return PreferenceName(raw)
    except ValueError:
        raise RefusedError("setting") from None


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


def settings_json(settings: HouseSettings) -> dict[str, object]:
    return {
        "settings": {
            setting.name.value: {
                "value": plain_value(setting.value),
                "default": plain_value(setting.default),
                "set_by": None if setting.set_by is None else setting.set_by.value,
            }
            for setting in settings.settings
        },
        "consoles": [
            {"id": console.device_id, "name": console.name, "allowed": console.allowed} for console in settings.consoles
        ],
        # The program's own release, so a person on the settings page can say which one runs.
        "version": version,
    }


def play_json(answer: PlayAnswer) -> dict[str, object]:
    return {
        "outcome": answer.outcome.value,
        "number": answer.number,
        "name": answer.name,
        "instead": answer.instead,
        "switched_on": answer.switched_on,
        "waiting_for": None if answer.waiting_for is None else answer.waiting_for.value,
    }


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
        "paused": status.paused,
        "now": {
            "number": playing.number,
            "name": playing.name,
            "station": playing.station,
            "shelf": None if playing.shelf is None else shelf_json(playing.shelf),
        },
        "speakers": [
            {
                "id": line.device_id,
                "name": line.name,
                "state": line.state.value,
                "power": line.power.value,
                "volume": line.volume,
                "protected": line.protected,
            }
            for line in status.speakers
        ],
        "volume": status.volume,
        "volume_step": status.volume_step,
        "play_bound_s": status.play_bound_s,
        "languages": list(languages),
    }
