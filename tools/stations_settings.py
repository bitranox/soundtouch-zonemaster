"""The curator's settings, read through ``lib_layered_config`` like the service's and the research scripts'.

Every number the curator works by - the vote and bitrate floors, how many checks run at once, how
much of a stream is read and for how long, how far votes must move to rewrite a line, how many
failed nights retire a station, how large a share of the library one night may retire - is a
setting with one default here, merged from six layers under a slug of its own so it never reads the
service's files or the research scripts':

    defaults -> app -> host -> user -> dotenv -> env

The defaults layer is ``tools/curate_stations.toml`` (plus ``tools/curate_stations.d/*.toml`` if a
checkout adds one, which is where a house's gitignored ``9N-curate-rnhome.toml`` goes). The tracked
file mirrors every default below and ``tests/test_stations_settings.py`` fails if the two disagree.
The command line's ``--data-dir``, ``--state-dir`` and ``--concurrency`` win over every layer.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Self, cast

from lib_layered_config import Config, default_env_prefix, read_config
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

__all__ = ["DEFAULT_FILE", "ENV_PREFIX", "CurateSettings", "SettingsError", "curate_settings", "load"]

VENDOR = "bitranox"
APP = "soundtouch-zonemaster-stations"
SLUG = "soundtouch-zonemaster-stations"

ENV_PREFIX = default_env_prefix(SLUG)
"""``SOUNDTOUCH_ZONEMASTER_STATIONS___``; ``curate.concurrency`` is ``..._CURATE__CONCURRENCY``."""

DEFAULT_FILE = Path(__file__).resolve().parent / "curate_stations.toml"


class SettingsError(ValueError):
    """A layer set a curator setting to a value it cannot run with."""


class CurateSettings(BaseModel):
    """The ``[curate]`` scope, each field with its one default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    data_dir: str = ""
    """The data repo checkout the night writes into. No default: it is one machine's path."""
    state_dir: str = "~/.local/state/soundtouch-zonemaster-stations"
    """Where the check history and the night's ledger live; on disk, never a tmpfs."""
    mirrors: tuple[str, ...] = Field(
        default=(
            "https://de1.api.radio-browser.info",
            "https://fi1.api.radio-browser.info",
            "https://de2.api.radio-browser.info",
        ),
        min_length=1,
    )
    """The fallback radio-browser servers, for a night on which DNS lists none; tried in this order."""
    page_size: int = Field(default=500, ge=1, le=100_000)
    attempts: int = Field(default=4, ge=1, le=20)
    """How many passes over radio-browser are begun, across the mirrors, before the night gives up."""
    retry_pause_s: float = Field(default=3.0, ge=0, le=300)
    page_timeout_s: float = Field(default=60.0, gt=0, le=600)
    """The deadline for one page, from the request to its last byte."""
    max_pages: int = Field(default=1000, ge=1, le=1_000_000)
    """The most pages one pass over radio-browser may read before it is called broken and the next mirror
    begins one. ``max_pages`` times ``page_size`` bounds how many stations one pass may read. A night
    reads only down to ``country_floor``, so the cap only has to cover the whole catalogue
    (radio-browser's ``/json/stats`` gives its size), and the default covers several times that, so a
    growing catalogue does not hit it. A smaller ``page_size`` needs a larger cap."""
    min_source_fraction: float = Field(default=0.5, ge=0, le=1)
    """A source with fewer rows than this share of last night's active stations refuses the night."""
    world_floor: int = Field(default=50, ge=0)
    country_floor: int = Field(default=5, ge=0)
    vote_move_percent: int = Field(default=25, ge=0, le=10_000)
    """A station's line is rewritten for its votes alone when they move by at least this percent of the
    line's votes and by ``vote_move_votes``, or cross ``world_floor`` or ``country_floor``. A whole
    percent, so the comparison is exact in integers."""
    vote_move_votes: int = Field(default=10, ge=0)
    """The fewest votes a move must span, beside ``vote_move_percent``, to rewrite a line on its own."""
    mp3_floor_kbps: int = Field(default=64, ge=0)
    aac_floor_kbps: int = Field(default=32, ge=0)
    concurrency: int = Field(default=50, ge=1, le=1000)
    per_host: int = Field(default=4, ge=1, le=1000)
    """At most this many of the ``concurrency`` checks run against one host at a time."""
    read_bytes: int = Field(default=16_384, ge=1024, le=1_048_576)
    timeout_s: float = Field(default=10.0, gt=0, le=300)
    retire_after_nights: int = Field(default=7, ge=1, le=365)
    max_retire_fraction: float = Field(default=0.10, ge=0, le=1)
    history_days: int = Field(default=60, ge=1, le=3650)
    """How long the check history remembers a night; at least ``retire_after_nights``."""

    @model_validator(mode="after")
    def _floors_and_history_agree(self) -> Self:
        if self.country_floor > self.world_floor:
            message = f"country_floor ({self.country_floor}) may not exceed world_floor ({self.world_floor})"
            raise ValueError(message)
        if self.history_days < self.retire_after_nights:
            message = f"history_days ({self.history_days}) must cover retire_after_nights ({self.retire_after_nights})"
            raise ValueError(message)
        return self


def load(*, default_file: Path | None = DEFAULT_FILE, start_dir: Path | None = None) -> Config:
    """The six layers, merged. ``start_dir`` seeds the search for a ``.env`` (the working directory when None)."""
    usable = default_file if default_file is not None and default_file.is_file() else None
    return read_config(
        vendor=VENDOR,
        app=APP,
        slug=SLUG,
        default_file=usable,
        start_dir=None if start_dir is None else str(start_dir),
    )


def curate_settings(config: Config, **overrides: object) -> CurateSettings:
    """The ``[curate]`` scope with ``overrides`` (the command line's, None meaning not given) laid on top."""
    section: object = config.get("curate", default={})
    if not isinstance(section, Mapping):
        message = f"[curate] must be a table, got {type(section).__name__}"
        raise SettingsError(message)
    values = dict(cast("Mapping[str, object]", section))
    values.update({key: value for key, value in overrides.items() if value is not None})
    try:
        return CurateSettings.model_validate(values)
    except ValidationError as exc:
        lines = [f"curate.{'.'.join(str(p) for p in e['loc']) or '*'}: {e['msg']}" for e in exc.errors()]
        raise SettingsError("; ".join(lines)) from None
