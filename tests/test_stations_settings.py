"""The curator's settings: one default per number, the tracked file mirroring it, and every layer above it.

The suite's conftest points every config layer above the defaults at an empty directory of its own,
and each test here starts the ``.env`` search in its own temporary directory, so what is read is
the tracked file plus what the test sets.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from stations_settings import DEFAULT_FILE, ENV_PREFIX, CurateSettings, SettingsError, curate_settings, load


def test_the_tracked_file_mirrors_every_default() -> None:
    tracked = tomllib.loads(DEFAULT_FILE.read_text(encoding="utf-8"))["curate"]
    defaults = CurateSettings().model_dump()
    assert set(tracked) == set(defaults) - {"data_dir"}, "data_dir is shown commented out: it is one machine's path"
    assert CurateSettings.model_validate(tracked) == CurateSettings()


def test_the_global_constraints_numbers_are_the_defaults(tmp_path: Path) -> None:
    settings = curate_settings(load(start_dir=tmp_path))
    assert (settings.world_floor, settings.country_floor) == (50, 5)
    assert (settings.mp3_floor_kbps, settings.aac_floor_kbps) == (64, 32)
    assert (settings.concurrency, settings.read_bytes, settings.timeout_s) == (50, 16_384, 10.0)
    assert (settings.retire_after_nights, settings.max_retire_fraction) == (7, 0.10)


def test_the_environment_layer_overrides_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(f"{ENV_PREFIX}CURATE__CONCURRENCY", "7")
    assert ENV_PREFIX == "SOUNDTOUCH_ZONEMASTER_STATIONS___"
    assert curate_settings(load(start_dir=tmp_path)).concurrency == 7


def test_the_command_line_wins_and_none_means_not_given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(f"{ENV_PREFIX}CURATE__CONCURRENCY", "7")
    settings = curate_settings(load(start_dir=tmp_path), concurrency=3, data_dir=None)
    assert (settings.concurrency, settings.data_dir) == (3, "")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"world_floor": 4}, "curate.*: Value error, country_floor (5) may not exceed world_floor (4)"),
        ({"history_days": 6}, "history_days (6) must cover retire_after_nights (7)"),
        ({"concurrency": 0}, "curate.concurrency: Input should be greater than or equal to 1"),
        ({"concurrensy": 5}, "curate.concurrensy: Extra inputs are not permitted"),
        ({"mirrors": []}, "curate.mirrors: Tuple should have at least 1 item"),
    ],
)
def test_a_value_the_curator_cannot_run_with_is_refused_by_name(
    tmp_path: Path, overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(SettingsError) as refused:
        curate_settings(load(start_dir=tmp_path), **overrides)
    assert message in str(refused.value)


def test_a_missing_defaults_file_still_runs_on_the_coded_defaults(tmp_path: Path) -> None:
    settings = curate_settings(load(default_file=tmp_path / "absent.toml", start_dir=tmp_path))
    assert settings == CurateSettings()
