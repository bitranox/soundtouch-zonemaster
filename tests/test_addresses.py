"""The address rules live in the domain, and the station line format uses the same objects.

The rules themselves are pinned case by case in ``tests/test_station_line.py``, which imports them
through ``station_line`` and stays unchanged; this file pins the one thing a move could break
silently: that there is ONE copy of each rule, so the curator, the checker and the house's
library cannot come to judge the same address two ways.
"""

from __future__ import annotations

import pytest

from soundtouch_zonemaster.adapters.files import station_line
from soundtouch_zonemaster.domain import addresses

pytestmark = pytest.mark.os_agnostic

_MOVED = (
    "is_public_host",
    "names_a_non_public_host",
    "names_a_home_network_host",
    "names_an_invalid_dns_host",
)


@pytest.mark.parametrize("name", _MOVED)
def test_the_station_line_exposes_the_domain_rule_itself(name: str) -> None:
    assert getattr(station_line, name) is getattr(addresses, name)


@pytest.mark.parametrize("name", _MOVED)
def test_each_rule_is_public_in_both_modules(name: str) -> None:
    assert name in addresses.__all__
    assert name in station_line.__all__


@pytest.mark.parametrize(
    ("address", "host"),
    [
        ("http://Example.ORG./live", "example.org"),
        ("https://192.0.2.7:8000/x", "192.0.2.7"),
        ("ftp://example.org/x", None),
        ("http://exa mple.org/x", None),
        ("http://example.org:99999/x", None),
        ("http:///x", None),
    ],
)
def test_http_host_is_the_host_the_rules_judge(address: str, host: str | None) -> None:
    assert addresses.http_host(address) == host
