"""membership.idle_off_min: how long a paused or run-out house keeps its speakers on, read through every layer."""

import math
from typing import TYPE_CHECKING

import pytest

from soundtouch_zonemaster.adapters.cli.boundary import parse_service_options
from soundtouch_zonemaster.adapters.config.loader import get_config
from soundtouch_zonemaster.adapters.config.settings_map import SETTINGS, service_settings
from soundtouch_zonemaster.application.outcome import ExitCode, OptionsError

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_zonemaster.application.options import ServiceOptions


def _record(tmp_path: Path, **membership: object) -> ServiceOptions:
    """The record the shipped defaults make, with ``membership`` laid over them as a config file would."""
    configured = service_settings(get_config())
    configured.update({SETTINGS[f"membership.{key}"]: value for key, value in membership.items()})
    return parse_service_options(
        bind_ip="192.0.2.1",
        device_id="AABBCC0000A1",
        database=str(tmp_path / "zonemaster.sqlite"),
        registry_url=None,
        allow_console=(),
        unreachable_timeout_s=None,
        dial_window_s=None,
        mpd_host=None,
        mpd_port=None,
        mpd_rewind_s=None,
        configured=configured,
    )


def test_the_idle_time_is_thirty_minutes_until_it_is_configured(isolated_config_layers: Path, tmp_path: Path) -> None:
    assert SETTINGS["membership.idle_off_min"] == "idle_off_min"
    assert _record(tmp_path).idle_off_min == 30.0
    assert _record(tmp_path, idle_off_min=5).idle_off_min == 5.0
    assert _record(tmp_path, idle_off_min=0).idle_off_min == 0.0, "zero is never"
    assert _record(tmp_path, idle_off_min=1).idle_off_min == 1.0, "the shortest idle time"
    assert _record(tmp_path, idle_off_min=1440).idle_off_min == 1440.0, "the longest: a day"


def test_the_idle_time_is_read_from_the_environment(
    isolated_config_layers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOUNDTOUCH_ZONEMASTER___MEMBERSHIP__IDLE_OFF_MIN", "12.5")
    assert _record(tmp_path).idle_off_min == 12.5


@pytest.mark.parametrize(
    ("minutes", "why"),
    [
        (-1.0, r"must be 0 \(never\) or more minutes, not -1\.0"),
        (-0.001, r"must be 0 \(never\) or more minutes, not -0\.001"),
        (0.01, r"must be 0 \(never\) or at least 1 minute, not 0\.01"),
        (0.999, r"must be 0 \(never\) or at least 1 minute, not 0\.999"),
        (1440.5, r"must be at most 1440 minutes \(a day\), not 1440\.5"),
        (math.inf, "must be finite, not inf"),
        (math.nan, "must be finite, not nan"),
    ],
)
def test_an_idle_time_that_is_no_number_of_minutes_is_refused_by_name(
    isolated_config_layers: Path, tmp_path: Path, minutes: float, why: str
) -> None:
    with pytest.raises(OptionsError, match=rf"^refused: membership\.idle_off_min {why}$") as caught:
        _record(tmp_path, idle_off_min=minutes)
    assert caught.value.exit_code is ExitCode.REFUSED
