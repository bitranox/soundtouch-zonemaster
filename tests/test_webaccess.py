"""Who may open the house's web page: the TCP peer against the configured subnets, nothing else."""

from typing import TYPE_CHECKING

import pytest

from soundtouch_zonemaster.domain.webaccess import (
    MAX_HOST_NAMES,
    MAX_SUBNETS,
    AllowedSubnets,
    HostNameError,
    ListenAddressError,
    PageAddress,
    SubnetError,
    parse_host_names,
    parse_listen_address,
    plain_peer,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

HOUSE = AllowedSubnets.parse(["192.0.2.0/24", "2001:db8::/32"])


@pytest.mark.parametrize("peer", ["192.0.2.1", "192.0.2.254", "2001:db8::7"])
def test_a_peer_inside_an_allowed_subnet_may_open_the_page(peer: str) -> None:
    assert HOUSE.allows(peer)


@pytest.mark.parametrize("peer", ["198.51.100.1", "192.0.3.1", "2001:db9::1", "127.0.0.1", "::1"])
def test_a_peer_outside_every_allowed_subnet_is_refused(peer: str) -> None:
    assert not HOUSE.allows(peer)


def test_a_mapped_ipv6_peer_is_judged_as_its_ipv4_address() -> None:
    assert HOUSE.allows("::ffff:192.0.2.7")
    assert not HOUSE.allows("::ffff:198.51.100.7")


def test_an_ipv6_peer_with_a_scope_id_is_judged() -> None:
    assert AllowedSubnets.parse(["fe80::/10"]).allows("fe80::1%eth0")
    assert not HOUSE.allows("fe80::1%eth0")


@pytest.mark.parametrize("peer", [None, "", "testclient", "192.0.2.1:8400", "192.0.2.300"])
def test_a_peer_that_is_no_address_is_refused(peer: str | None) -> None:
    assert not HOUSE.allows(peer)


def test_no_subnets_means_the_page_is_off() -> None:
    off = AllowedSubnets.parse([])
    assert (off.page_is_on, off.allows("192.0.2.1"), off.texts()) == (False, False, ())
    assert HOUSE.page_is_on


def test_a_bare_string_is_refused_as_a_whole() -> None:
    with pytest.raises(SubnetError, match="a list of subnets") as caught:
        AllowedSubnets.parse("192.0.2.0/24")
    assert "'192.0.2.0/24'" in str(caught.value)


@pytest.mark.parametrize("text", ["192.0.2.5/24", "2001:db8::1/32"])
def test_a_subnet_with_host_bits_is_refused(text: str) -> None:
    with pytest.raises(SubnetError, match="host bits"):
        AllowedSubnets.parse([text])


@pytest.mark.parametrize("text", ["", "lan", "192.0.2.0/33", " 192.0.2.0/24", "x" * 65])
def test_text_that_is_no_subnet_is_refused_naming_it(text: str) -> None:
    with pytest.raises(SubnetError, match="not a subnet"):
        AllowedSubnets.parse([text])


def test_a_bare_address_is_a_subnet_of_one() -> None:
    assert AllowedSubnets.parse(["192.0.2.1"]).texts() == ("192.0.2.1/32",)


def test_a_repeated_subnet_is_kept_once_in_the_order_given() -> None:
    subnets = AllowedSubnets.parse(["198.51.100.0/24", "192.0.2.0/24", "198.51.100.0/24"])
    assert subnets.texts() == ("198.51.100.0/24", "192.0.2.0/24")


def test_more_subnets_than_the_cap_are_refused() -> None:
    texts = [f"10.0.{n}.0/24" for n in range(MAX_SUBNETS + 1)]
    with pytest.raises(SubnetError, match=f"at most {MAX_SUBNETS}"):
        AllowedSubnets.parse(texts)
    assert len(AllowedSubnets.parse(texts[:-1]).networks) == MAX_SUBNETS


def test_the_cap_stops_reading_an_endless_list() -> None:
    read = 0

    def endless() -> Iterator[str]:
        nonlocal read
        while True:
            read += 1
            yield f"10.{read // 256 % 256}.{read % 256}.0/24"

    with pytest.raises(SubnetError):
        AllowedSubnets.parse(endless())
    assert read == MAX_SUBNETS + 1


SITE = PageAddress(host="192.0.2.1", port=8400, names=("radio", "radio.home.arpa"))


@pytest.mark.parametrize("header", ["192.0.2.1", "192.0.2.1:8400", "radio", "radio:8400", "RADIO.home.arpa:8400"])
def test_a_host_header_naming_the_page_is_answered(header: str) -> None:
    assert SITE.allows_host(header)


@pytest.mark.parametrize(
    "header",
    [None, "", "evil.example", "evil.example:8400", "192.0.2.1:8401", "192.0.2.10", "radio.evil.example", "a:8400:1"],
)
def test_a_host_header_naming_anything_else_is_refused(header: str | None) -> None:
    assert not SITE.allows_host(header)


def test_an_ipv6_page_is_named_in_brackets() -> None:
    page = PageAddress(host="2001:db8::1", port=8400)
    assert page.allows_host("[2001:db8::1]:8400")
    assert page.allows_host("[2001:DB8::1]")
    assert not page.allows_host("2001:db8::1")
    assert page.url == "http://[2001:db8::1]:8400/"


def test_host_names_are_kept_once_in_the_order_given() -> None:
    assert parse_host_names(["zone-box", "radio.home.arpa", "zone-box"]) == ("zone-box", "radio.home.arpa")
    assert parse_host_names([]) == ()


@pytest.mark.parametrize(
    "text", ["", "ZONE-BOX", "-radio", "radio-", "ra dio", "radio..home", "a" * 64, "radio_1", "x." * 127 + "x"]
)
def test_text_that_is_no_lower_case_host_name_is_refused(text: str) -> None:
    with pytest.raises(HostNameError, match="not a host name"):
        parse_host_names([text])


def test_a_bare_string_of_host_names_is_refused_as_a_whole() -> None:
    with pytest.raises(HostNameError, match="a list of host names"):
        parse_host_names("zone-box")


def test_more_host_names_than_the_cap_are_refused() -> None:
    names = [f"radio{n}" for n in range(MAX_HOST_NAMES + 1)]
    with pytest.raises(HostNameError, match=f"at most {MAX_HOST_NAMES}"):
        parse_host_names(names)
    assert len(parse_host_names(names[:-1])) == MAX_HOST_NAMES


def test_an_address_written_as_its_ipv4_literal_is_a_host_name() -> None:
    """A Tailscale address is how a browser outside the house names the page; host_names must take it."""
    assert parse_host_names(["100.64.0.1"]) == ("100.64.0.1",)
    page = PageAddress.serving(zone_ip="192.0.2.1", listen="0.0.0.0", port=8400, names=("100.64.0.1",))
    assert page.allows_host("100.64.0.1:8400")
    assert page.allows_host("100.64.0.1")


def test_no_listen_address_serves_the_page_exactly_where_it_always_was() -> None:
    page = PageAddress.serving(zone_ip="192.0.2.1", listen="", port=8400, names=("radio",))
    assert page == PageAddress(host="192.0.2.1", port=8400, names=("radio",))
    assert (page.bind_host, page.url, page.listens_everywhere) == ("192.0.2.1", "http://192.0.2.1:8400/", False)


def test_no_listen_address_never_reads_a_wildcard_zone_address_as_the_page_s_own() -> None:
    """A zone bound to 0.0.0.0 is a mistake of its own; the page says it as it always did."""
    page = PageAddress.serving(zone_ip="0.0.0.0", listen="", port=8400, names=())
    assert (page.bind_host, page.listens_everywhere, page.url) == ("0.0.0.0", False, "http://0.0.0.0:8400/")


@pytest.mark.parametrize("wildcard", ["0.0.0.0", "::"])
def test_a_wildcard_listener_is_named_by_the_zone_address_never_by_the_wildcard(wildcard: str) -> None:
    page = PageAddress.serving(zone_ip="192.0.2.1", listen=wildcard, port=8400, names=("radio",))
    assert (page.bind_host, page.listens_everywhere) == (wildcard, True)
    assert page.url == "http://192.0.2.1:8400/"
    assert page.allows_host("192.0.2.1:8400")
    assert page.allows_host("radio:8400")
    for header in ("0.0.0.0", "0.0.0.0:8400", "[::]", "[::]:8400", "::"):
        assert not page.allows_host(header), header


def test_a_concrete_listen_address_is_the_page_s_own_address_and_the_zone_s_is_not() -> None:
    page = PageAddress.serving(zone_ip="192.0.2.1", listen="198.51.100.7", port=8400, names=())
    assert (page.bind_host, page.listens_everywhere) == ("198.51.100.7", False)
    assert page.url == "http://198.51.100.7:8400/"
    assert page.allows_host("198.51.100.7:8400")
    assert not page.allows_host("192.0.2.1:8400")


@pytest.mark.parametrize(
    ("text", "held"),
    [
        ("0.0.0.0", "0.0.0.0"),
        ("::", "::"),
        ("::0", "::"),
        ("198.51.100.7", "198.51.100.7"),
        ("2001:DB8::1", "2001:db8::1"),
    ],
)
def test_a_listen_address_is_held_written_canonically(text: str, held: str) -> None:
    assert parse_listen_address(text) == held


@pytest.mark.parametrize(
    "text",
    [
        "",
        " 192.0.2.1",
        "localhost",
        "radio.home.arpa",
        "192.0.2.0/24",
        "192.0.2.1:8400",
        "[::]",
        "fe80::1%eth0",
        "1" * 100,
        0,
        None,
    ],
)
def test_anything_but_an_address_literal_is_refused_as_a_listen_address(text: object) -> None:
    with pytest.raises(ListenAddressError, match="is not an IPv4 or IPv6 address"):
        parse_listen_address(text)


@pytest.mark.parametrize(
    ("host", "port", "url"),
    [
        ("192.0.2.1", 80, "http://192.0.2.1/"),
        ("2001:db8::1", 80, "http://[2001:db8::1]/"),
        ("192.0.2.1", 8080, "http://192.0.2.1:8080/"),
    ],
)
def test_the_url_names_the_port_only_when_a_browser_needs_it(host: str, port: int, url: str) -> None:
    page = PageAddress(host=host, port=port)
    assert page.url == url
    assert page.allows_host(url.removeprefix("http://").removesuffix("/")), "the page answers the name its URL gives"


@pytest.mark.parametrize("written", ["fd7a:115c:a1e0::1", "FD7A:115C:A1E0:0::1"])
def test_an_ipv6_address_among_the_host_names_is_answered_in_brackets(written: str) -> None:
    """A tailnet may give no DNS name for its IPv6 address, so a browser can only name the address itself."""
    names = parse_host_names([written])
    assert names == ("fd7a:115c:a1e0::1",)
    page = PageAddress.serving(zone_ip="192.0.2.1", listen="::", port=8400, names=names)
    assert page.allows_host("[fd7a:115c:a1e0::1]:8400")
    assert page.allows_host("[fd7a:115c:a1e0::1]")
    assert not page.allows_host("fd7a:115c:a1e0::1")
    assert not page.allows_host("[fd7a:115c:a1e0::2]:8400")


@pytest.mark.parametrize("text", ["fe80::1%eth0", "[2001:db8::1]", "2001:db8::/32", "2001:db8::g", "radio:8400"])
def test_text_with_a_colon_that_is_no_plain_ipv6_address_is_no_host_name(text: str) -> None:
    with pytest.raises(HostNameError, match="not a host name"):
        parse_host_names([text])


@pytest.mark.parametrize(
    ("peer", "shown"),
    [
        ("::ffff:192.0.2.7", "192.0.2.7"),
        ("192.0.2.7", "192.0.2.7"),
        ("2001:db8::7", "2001:db8::7"),
        ("testclient", "testclient"),
        (None, None),
    ],
)
def test_a_peer_is_written_as_the_address_it_has_in_the_house(peer: str | None, shown: str | None) -> None:
    assert plain_peer(peer) == shown
