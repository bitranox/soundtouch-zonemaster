"""The house's favourite library stations: bookmarks on the web page, never channels.

A favourite names a station and the SHELF it was starred from, and the page shows it under its
permanent number on that shelf - a number the library never gives to another station, where a
short rank (2111 to 2116) names whichever station stands in that place today. Favourites are not
part of the house channel list: they get no house number and are not exported.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    # Annotations only (ruff TC001): the module names Shelf in field types and never builds one.
    from .library import Shelf

__all__ = ["MAX_FAVOURITES", "Favourite", "FavouriteRefusal", "FavouriteRefusedError", "FavouriteRow"]

MAX_FAVOURITES: Final = 100
"""More than a list a person scrolls; a cap so one page answer stays small."""


@dataclass(frozen=True, slots=True)
class Favourite:
    """One starred station, on the shelf it was starred from."""

    station: str
    shelf: Shelf


@dataclass(frozen=True, slots=True)
class FavouriteRow:
    """A favourite as the page shows it: its permanent number there, its name, whether it still plays.

    ``name`` is empty and ``active`` false for a station that is no longer in the library at all:
    an update loads only the lines the data repo holds now, so a station that left it (or whose
    line came back unreadable) has no name to show, while its number stays valid.
    """

    favourite: Favourite
    number: str
    name: str
    active: bool


class FavouriteRefusal(StrEnum):
    """Why a favourite was not kept."""

    FULL = "full"
    NOT_ON_THE_SHELF = "not_on_the_shelf"


class FavouriteRefusedError(ValueError):
    """A favourite the house will not keep, and why."""

    def __init__(self, refusal: FavouriteRefusal, favourite: Favourite) -> None:
        self.refusal = refusal
        self.favourite = favourite
        shelf = f"{favourite.shelf.kind.value}{favourite.shelf.key}"
        super().__init__(f"favourite {favourite.station} on shelf {shelf} refused: {refusal.value}")
