"""What the web page's settings show: every preference with its default, and the house's consoles.

The preferences are the ones ``domain/preferences.py`` rules; these records add what a page needs
beside a value, which is the value it goes back to and whether somebody set it. A console is listed
whether or not it is allowed into the house, because allowing one is what the page is for.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .preferences import PreferenceName, PreferenceSource, value_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from .preferences import HousePreferences, PreferenceRow, PreferenceValue
    from .speakers import Speaker

__all__ = ["HouseConsole", "HouseSetting", "HouseSettings", "house_settings"]


@dataclass(frozen=True, slots=True, kw_only=True)
class HouseSetting:
    """One preference: what the house runs on, what the configuration says, and who set it."""

    name: PreferenceName
    value: PreferenceValue
    default: PreferenceValue
    """The configuration's value, which holds again once the setting is put back."""
    set_by: PreferenceSource | None
    """``None`` while the configuration decides."""


@dataclass(frozen=True, slots=True, kw_only=True)
class HouseConsole:
    """A console the house knows, and whether it may play with the house."""

    device_id: str
    name: str
    allowed: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class HouseSettings:
    """Every preference, in the order they are declared, and the consoles by name."""

    settings: tuple[HouseSetting, ...]
    consoles: tuple[HouseConsole, ...]


def house_settings(
    *,
    in_use: HousePreferences,
    configured: HousePreferences,
    set_by: Mapping[PreferenceName, PreferenceRow],
    speakers: Iterable[Speaker],
) -> HouseSettings:
    """The page's settings from what the service runs on; ``speakers`` that are no consoles are left out."""
    return HouseSettings(
        settings=tuple(
            HouseSetting(
                name=name,
                value=value_of(in_use, name),
                default=value_of(configured, name),
                set_by=PreferenceSource(set_by[name].source) if name in set_by else None,
            )
            for name in PreferenceName
        ),
        consoles=tuple(
            sorted(
                (
                    HouseConsole(
                        device_id=speaker.device_id,
                        name=speaker.name,
                        allowed=speaker.device_id in in_use.consoles_allowed,
                    )
                    for speaker in speakers
                    if speaker.is_console
                ),
                key=lambda console: (console.name, console.device_id),
            )
        ),
    )
