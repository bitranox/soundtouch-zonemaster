"""Who may open the house's web page: the subnets it answers, judged on the TCP peer alone.

The page has no login (the radio-library design, section 4), so the only door is the address the
connection came from. It is the PEER address and never anything a request says about itself: a
header such as ``X-Forwarded-For`` is written by the client, and a page that believed it would open
to anybody who typed one.

An empty list is no page at all rather than a page for nobody: the shipped default exposes nothing,
and a house opts in by naming its own subnets.

The ``Host`` header is the one thing a request says about itself that IS judged, and only to refuse:
a browser writes there the name it was given, so a page on another site whose own name was pointed
at this address (DNS rebinding) names that site, and is refused even from an allowed peer.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "MAX_HOST_NAMES",
    "MAX_SUBNETS",
    "AllowedSubnets",
    "HostNameError",
    "PageAddress",
    "SubnetError",
    "parse_host_names",
]

MAX_SUBNETS: Final = 32
"""More subnets than any house has; a longer list is a mistake in the configuration."""

_MAX_SUBNET_CHARS: Final = 64
"""Longer than any subnet's text (an IPv6 one with a prefix is at most 43 characters)."""

MAX_HOST_NAMES: Final = 16
"""More names than any house gives its machine; a longer list is a mistake in the configuration."""

_MAX_HOST_NAME_CHARS: Final = 253
"""The longest name DNS can carry, written without its trailing dot."""

_LABEL: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
"""One dot-separated part of a host name: ASCII lower case, digits and inner hyphens, 1 to 63 long."""

type _Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class SubnetError(ValueError):
    """A configured subnet that is not one; the message says what was wrong and quotes it."""


class HostNameError(ValueError):
    """A configured host name that is not one; the message says what was wrong and quotes it."""


@dataclass(frozen=True, slots=True)
class AllowedSubnets:
    """The subnets whose hosts may open the page; none means the page is off."""

    networks: tuple[_Network, ...] = ()

    @classmethod
    def parse(cls, given: Iterable[str]) -> AllowedSubnets:
        """The subnets ``given`` names, each written ``address/prefix`` with no host bits.

        A bare string is refused as a whole: read as the iterable it also is, ``"192.0.2.0/24"``
        would be refused character by character, and the environment layer hands a variable over
        as exactly such a string unless it is written as a list. A repeated subnet is kept once,
        where it was first given. Reading stops one past the cap, whatever the list's length, so the
        cap counts entries as written, repeats included.
        """
        if isinstance(given, str):
            message = f"must be a list of subnets written address/prefix, not the bare text {given!r}"
            raise SubnetError(message)
        networks: list[_Network] = []
        for text in given:
            networks.append(_network_or_refuse(text))
            if len(networks) > MAX_SUBNETS:
                message = f"must hold at most {MAX_SUBNETS} subnets"
                raise SubnetError(message)
        return cls(tuple(dict.fromkeys(networks)))

    @property
    def page_is_on(self) -> bool:
        """Whether any host may open the page at all."""
        return bool(self.networks)

    def texts(self) -> tuple[str, ...]:
        """The subnets written the way ``parse`` reads them back, in the order given."""
        return tuple(str(network) for network in self.networks)

    def allows(self, peer: str | None) -> bool:
        """Whether a connection from ``peer`` may be answered.

        An IPv4 peer reaching an IPv6 socket arrives as ``::ffff:a.b.c.d`` and is judged as the
        IPv4 address it is. Anything that is not an address - no peer at all (a unix socket), a
        test client's name, an address with a port - is refused. An IPv4 address held against an
        IPv6 subnet (or the other way round) is simply not in it: ``in`` compares versions first.
        """
        if not peer:
            return False
        try:
            address = ipaddress.ip_address(peer)
        except ValueError:
            return False
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            return any(address.ipv4_mapped in network for network in self.networks)
        return any(address in network for network in self.networks)


def _network_or_refuse(text: object) -> _Network:
    """The subnet ``text`` names, or a ``SubnetError`` saying why it names none.

    A subnet written with host bits is told apart from text that is no subnet at all by parsing it
    a second time without the strict rule, rather than by reading the stdlib's message: the
    message is the library's wording and may change between releases, the second parse cannot.
    """
    not_a_subnet = f"{text!r} is not a subnet written address/prefix"
    if not isinstance(text, str) or not 0 < len(text) <= _MAX_SUBNET_CHARS:
        raise SubnetError(not_a_subnet)
    try:
        return ipaddress.ip_network(text, strict=True)
    except ValueError:
        pass
    try:
        ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise SubnetError(not_a_subnet) from None
    message = f"{text!r} has host bits set; write the subnet's own address"
    raise SubnetError(message)


def parse_host_names(given: Iterable[str]) -> tuple[str, ...]:
    """The names ``given``, each a lower-case DNS name, kept once each in the order given.

    A bare string is refused as a whole, for the reason ``AllowedSubnets.parse`` gives. Upper case
    is refused rather than folded: the setting is written once, and a name that reads differently
    in the file than in the log is a second thing to check. Reading stops one past the cap.
    """
    if isinstance(given, str):
        message = f"must be a list of host names, not the bare text {given!r}"
        raise HostNameError(message)
    names: list[str] = []
    for text in given:
        names.append(_host_name_or_refuse(text))
        if len(names) > MAX_HOST_NAMES:
            message = f"must hold at most {MAX_HOST_NAMES} host names"
            raise HostNameError(message)
    return tuple(dict.fromkeys(names))


def _host_name_or_refuse(text: object) -> str:
    """``text`` itself when it is a lower-case DNS name, or a ``HostNameError`` quoting it."""
    if (
        not isinstance(text, str)
        or not 0 < len(text) <= _MAX_HOST_NAME_CHARS
        or not all(_LABEL.fullmatch(label) for label in text.split("."))
    ):
        message = f"{text!r} is not a host name written in lower case (letters, digits, hyphens, dots)"
        raise HostNameError(message)
    return text


@dataclass(frozen=True, slots=True)
class PageAddress:
    """Where the page listens, and every name a browser may give it in the ``Host`` header.

    ``names`` are trusted here: they come from ``parse_host_names`` through the options record. An
    IPv6 address is named in brackets, the way a browser writes it into ``Host``; the address is
    compared as written in ``host``, case aside, so a browser must be given the address ``url``
    prints.
    """

    host: str
    port: int
    names: tuple[str, ...] = ()
    _accepted: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        bare = (_literal(self.host).lower(), *self.names)
        object.__setattr__(self, "_accepted", frozenset((*bare, *(f"{name}:{self.port}" for name in bare))))

    @property
    def url(self) -> str:
        """The page's address as a browser on the subnet would open it."""
        return f"http://{_literal(self.host)}:{self.port}/"

    def allows_host(self, header: str | None) -> bool:
        """Whether a request's ``Host`` names this page: its address or a configured name, port or no port."""
        if not header:
            return False
        return header.lower() in self._accepted


def _literal(host: str) -> str:
    """``host`` as it stands in a URL: an IPv6 address in brackets, anything else as it is."""
    return f"[{host}]" if ":" in host else host
