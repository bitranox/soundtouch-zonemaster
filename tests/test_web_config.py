"""The [web] scope: the page's port and the subnets that may open it, read through every layer."""

import dataclasses
from pathlib import Path

import pytest

from soundtouch_zonemaster.adapters.cli.boundary import parse_service_options
from soundtouch_zonemaster.adapters.config.loader import get_config
from soundtouch_zonemaster.adapters.config.settings_map import SETTINGS, service_settings
from soundtouch_zonemaster.adapters.soundtouch import connections
from soundtouch_zonemaster.application.options import WEB_PORT, ZONE_PORTS, ServiceOptions
from soundtouch_zonemaster.application.outcome import ExitCode, OptionsError
from soundtouch_zonemaster.domain.webaccess import PageAddress


def _web_record(tmp_path: Path, **web: object) -> ServiceOptions:
    """The record the shipped defaults make, with ``web`` laid over them as a config file would."""
    configured = service_settings(get_config())
    configured.update({SETTINGS[f"web.{key}"]: value for key, value in web.items()})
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


def test_the_web_scope_holds_the_listen_address_the_port_the_subnets_the_names_and_the_volume_step() -> None:
    web = sorted(path for path in SETTINGS if path.startswith("web."))
    assert web == ["web.allowed_subnets", "web.bind_ip", "web.host_names", "web.port", "web.volume_step"]
    names = {field.name for field in dataclasses.fields(ServiceOptions)}
    assert {name for name in names if name.startswith("web_")} == {
        "web_bind_ip",
        "web_port",
        "web_allowed_subnets",
        "web_host_names",
        "web_volume_step",
    }


def test_the_shipped_settings_leave_the_page_off(isolated_config_layers: Path, tmp_path: Path) -> None:
    options = _web_record(tmp_path)
    assert (options.web_port, options.web_allowed_subnets, options.web_host_names) == (WEB_PORT, (), ())
    assert not options.page_access.page_is_on


@pytest.mark.parametrize("given", [None, ""])
def test_no_listen_address_leaves_the_page_on_the_zone_address(
    isolated_config_layers: Path, tmp_path: Path, given: str | None
) -> None:
    """Absent and empty are one case: the page binds zone.bind_ip and is the record it always was."""
    options = _web_record(tmp_path) if given is None else _web_record(tmp_path, bind_ip=given)
    assert options.web_bind_ip == ""
    assert options.page_address == PageAddress(host="192.0.2.1", port=WEB_PORT)
    assert options.page_address.bind_host == "192.0.2.1"


@pytest.mark.parametrize(("given", "held"), [("0.0.0.0", "0.0.0.0"), ("::0", "::")])
def test_a_wildcard_listen_address_reaches_the_page_and_the_zone_address_still_names_it(
    isolated_config_layers: Path, tmp_path: Path, given: str, held: str
) -> None:
    options = _web_record(tmp_path, bind_ip=given, host_names=["100.64.0.1"])
    assert options.web_bind_ip == held
    page = options.page_address
    assert (page.bind_host, page.host, page.listens_everywhere) == (held, "192.0.2.1", True)
    assert page.allows_host("192.0.2.1:8400")
    assert page.allows_host("100.64.0.1:8400")
    assert not page.allows_host("0.0.0.0:8400")
    assert options.bind_ip == "192.0.2.1"


def test_the_listen_address_is_read_from_the_environment(
    isolated_config_layers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOUNDTOUCH_ZONEMASTER___WEB__BIND_IP", "0.0.0.0")
    assert _web_record(tmp_path).web_bind_ip == "0.0.0.0"


@pytest.mark.parametrize("given", ["localhost", "192.0.2.0/24", "fe80::1%eth0", " 0.0.0.0"])
def test_a_listen_address_that_is_no_address_literal_is_refused_by_name(
    isolated_config_layers: Path, tmp_path: Path, given: str
) -> None:
    with pytest.raises(OptionsError, match=r"^refused: web\.bind_ip .* is not an IPv4 or IPv6 address") as caught:
        _web_record(tmp_path, bind_ip=given)
    assert caught.value.exit_code is ExitCode.REFUSED


@pytest.mark.parametrize("given", [0, 3232235521])
def test_a_listen_address_written_as_a_number_is_refused_by_name(
    isolated_config_layers: Path, tmp_path: Path, given: int
) -> None:
    """A TOML number is no address, though ``ipaddress`` would read an int as one."""
    with pytest.raises(OptionsError, match=rf"^refused: web\.bind_ip '{given}' is not an IPv4") as caught:
        _web_record(tmp_path, bind_ip=given)
    assert caught.value.exit_code is ExitCode.REFUSED


def test_configured_subnets_reach_the_record_written_back_canonically(
    isolated_config_layers: Path, tmp_path: Path
) -> None:
    options = _web_record(tmp_path, allowed_subnets=["192.0.2.0/24", "2001:DB8::/32"], port=8401)
    assert options.web_allowed_subnets == ("192.0.2.0/24", "2001:db8::/32")
    assert options.web_port == 8401
    assert options.page_access.allows("192.0.2.9")


def test_a_bare_string_for_allowed_subnets_is_refused_by_name(isolated_config_layers: Path, tmp_path: Path) -> None:
    with pytest.raises(OptionsError, match=r"web\.allowed_subnets must be a list") as caught:
        _web_record(tmp_path, allowed_subnets="192.0.2.0/24")
    assert caught.value.exit_code is ExitCode.REFUSED


def test_a_subnet_with_host_bits_is_refused_by_name(isolated_config_layers: Path, tmp_path: Path) -> None:
    with pytest.raises(OptionsError, match=r"web\.allowed_subnets '192\.0\.2\.5/24' has host bits"):
        _web_record(tmp_path, allowed_subnets=["192.0.2.5/24"])


@pytest.mark.parametrize("port", [*sorted(ZONE_PORTS), 6600])
def test_a_web_port_the_zone_or_mpd_uses_is_refused(isolated_config_layers: Path, tmp_path: Path, port: int) -> None:
    with pytest.raises(OptionsError, match=rf"web\.port must be a port the zone and MPD do not use.*not {port}$"):
        _web_record(tmp_path, port=port)


@pytest.mark.parametrize("port", [0, 65536])
def test_a_web_port_outside_the_tcp_range_is_refused(isolated_config_layers: Path, tmp_path: Path, port: int) -> None:
    with pytest.raises(OptionsError, match="the web port must be a port between"):
        _web_record(tmp_path, port=port)


def test_every_zone_port_is_one_a_soundtouch_adapter_module_names() -> None:
    """A port the master starts binding must join ZONE_PORTS, or the page could be configured onto it."""
    assert connections.DATA_PORT in ZONE_PORTS
    source = "\n".join(path.read_text(encoding="utf-8") for path in Path(connections.__file__).parent.glob("*.py"))
    for port in ZONE_PORTS:
        assert str(port) in source, f"{port} is in ZONE_PORTS but no SoundTouch adapter module names it"


def test_configured_host_names_reach_the_page_address(isolated_config_layers: Path, tmp_path: Path) -> None:
    options = _web_record(tmp_path, host_names=["zone-box", "radio.example.org"])
    assert options.web_host_names == ("zone-box", "radio.example.org")
    assert options.page_address.allows_host("zone-box:8400")
    assert options.page_address.allows_host("192.0.2.1:8400")
    assert not options.page_address.allows_host("evil.example")


def test_the_volume_step_is_two_until_it_is_configured(isolated_config_layers: Path, tmp_path: Path) -> None:
    assert _web_record(tmp_path).web_volume_step == 2
    assert _web_record(tmp_path, volume_step=10).web_volume_step == 10


def test_the_volume_step_is_read_from_the_environment(
    isolated_config_layers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOUNDTOUCH_ZONEMASTER___WEB__VOLUME_STEP", "1")
    assert _web_record(tmp_path).web_volume_step == 1


@pytest.mark.parametrize("step", [0, -1, 11])
def test_a_volume_step_outside_its_bounds_is_refused_by_name(
    isolated_config_layers: Path, tmp_path: Path, step: int
) -> None:
    with pytest.raises(OptionsError, match=rf"^refused: web\.volume_step must be 1 to 10, not {step}$") as caught:
        _web_record(tmp_path, volume_step=step)
    assert caught.value.exit_code is ExitCode.REFUSED


@pytest.mark.parametrize("names", ["zone-box", ["ZONE-BOX"], ["zone_box"]])
def test_host_names_that_are_no_list_of_lower_case_names_are_refused_by_name(
    isolated_config_layers: Path, tmp_path: Path, names: object
) -> None:
    with pytest.raises(OptionsError, match=r"web\.host_names ") as caught:
        _web_record(tmp_path, host_names=names)
    assert caught.value.exit_code is ExitCode.REFUSED
