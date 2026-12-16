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

Where the page LISTENS and what it is CALLED are two things once it listens on a wildcard (``0.0.0.0``
or ``::``): a wildcard is no address a browser can open, so the page is then named by the zone's own
address, and a ``Host`` naming the wildcard is refused like any other unknown name.
"""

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
    "ListenAddressError",
    "PageAddress",
    "SubnetError",
    "parse_host_names",
    "parse_listen_address",
    "plain_peer",
]

MAX_SUBNETS: Final = 32
"""More subnets than any house has; a longer list is a mistake in the configuration."""

_MAX_SUBNET_CHARS: Final = 64
"""Longer than any subnet's text (an IPv6 one with a prefix is at most 43 characters)."""

MAX_HOST_NAMES: Final = 16
"""More names than any house gives its machine; a longer list is a mistake in the configuration."""

_MAX_HOST_NAME_CHARS: Final = 253
"""The longest name DNS can carry, written without its trailing dot."""

_MAX_LISTEN_CHARS: Final = 45
"""Longer than any address literal without a zone (an IPv6 one with an embedded IPv4 is at most 45)."""

_HTTP_PORT: Final = 80
"""The port a browser asks when a URL names none, so a URL on it leaves the port out."""

_LABEL: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
"""One dot-separated part of a host name: ASCII lower case, digits and inner hyphens, 1 to 63 long."""

type _Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class SubnetError(ValueError):
    """A configured subnet that is not one; the message says what was wrong and quotes it."""


class HostNameError(ValueError):
    """A configured host name that is not one; the message says what was wrong and quotes it."""


class ListenAddressError(ValueError):
    """A configured listen address that is not one; the message quotes it."""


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


def plain_peer(peer: str | None) -> str | None:
    """``peer`` as the house knows it: an IPv4 host on an IPv6 socket (``::ffff:a.b.c.d``) as IPv4."""
    if peer is None:
        return None
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return peer


def parse_host_names(given: Iterable[str]) -> tuple[str, ...]:
    """The names ``given``, each a lower-case DNS name or an address, kept once each in the order given.

    An IPv6 address is written bare (``2001:db8::1``) and held the way a browser spells it, short
    and in lower case; a machine may have one that no DNS name leads to.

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
    """``text`` when it is a lower-case DNS name or an address, or a ``HostNameError`` quoting it."""
    if isinstance(text, str) and ":" in text:
        # Only an IPv6 address has a colon, and the listen address's rule is the rule for one.
        try:
            return parse_listen_address(text)
        except ListenAddressError:
            pass
    if (
        not isinstance(text, str)
        or not 0 < len(text) <= _MAX_HOST_NAME_CHARS
        or not all(_LABEL.fullmatch(label) for label in text.split("."))
    ):
        message = f"{text!r} is not a host name written in lower case (letters, digits, hyphens, dots) or an IP address"
        raise HostNameError(message)
    return text


def parse_listen_address(text: object) -> str:
    """``text`` written canonically when it is one IPv4 or IPv6 address, the wildcards included.

    Only a literal: a name would be resolved at bind time, to whatever the resolver says then. An
    IPv6 address with a zone (``fe80::1%eth0``) is refused too: a browser writes the zone into
    ``Host`` as ``%25eth0``, so the page would answer no request it was opened by.
    """
    refusal = f"{text!r} is not an IPv4 or IPv6 address (no name, no prefix, no port, no zone)"
    if not isinstance(text, str) or not 0 < len(text) <= _MAX_LISTEN_CHARS:
        raise ListenAddressError(refusal)
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        raise ListenAddressError(refusal) from None
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
        raise ListenAddressError(refusal)
    return str(address)


def _is_wildcard(host: str) -> bool:
    """Whether ``host`` is ``0.0.0.0`` or ``::`` in any spelling; a name or no address at all is not."""
    try:
        return ipaddress.ip_address(host).is_unspecified
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class PageAddress:
    """Where the page listens, and every name a browser may give it in the ``Host`` header.

    ``names`` are trusted here: they come from ``parse_host_names`` through the options record. An
    IPv6 address is named in brackets, the way a browser writes it into ``Host``; the address is
    compared as written in ``host``, case aside, so a browser must be given the address ``url``
    prints.
    """

    host: str
    """The address the page is called by: in its URL and among the ``Host`` values it answers."""
    port: int
    names: tuple[str, ...] = ()
    listen: str = ""
    """Where the socket binds; empty binds ``host``. A wildcard here leaves ``host`` naming the page."""
    _accepted: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        bare = (_literal(self.host).lower(), *(_literal(name) for name in self.names))
        object.__setattr__(self, "_accepted", frozenset((*bare, *(f"{name}:{self.port}" for name in bare))))

    @classmethod
    def serving(cls, *, zone_ip: str, listen: str, port: int, names: tuple[str, ...]) -> PageAddress:
        """The page for a zone on ``zone_ip`` whose own listen address is ``listen`` (empty: none).

        No listen address is the page as it always was, on the zone's address and called by it. A
        wildcard binds every address and is still called by the zone's, the one address of the
        machine this program knows a browser can reach. Any other address is where the page is,
        and the zone's address is then not one of its names: nothing listens for the page there.
        """
        if not listen:
            return cls(host=zone_ip, port=port, names=names)
        return cls(host=zone_ip if _is_wildcard(listen) else listen, port=port, names=names, listen=listen)

    @property
    def bind_host(self) -> str:
        """The address the page's socket binds."""
        return self.listen or self.host

    @property
    def listens_everywhere(self) -> bool:
        """Whether the page's own listen address is a wildcard, so it is reached on every address.

        Asked of ``listen`` alone: with none, the page binds the zone's address whatever that is,
        and says so exactly as it always did.
        """
        return bool(self.listen) and _is_wildcard(self.listen)

    @property
    def url(self) -> str:
        """The page's address as a browser on the subnet would open it, the port left out when it is 80."""
        port = "" if self.port == _HTTP_PORT else f":{self.port}"
        return f"http://{_literal(self.host)}{port}/"

    @property
    def bind_text(self) -> str:
        """The address and port the page's socket binds, as one readable text."""
        return f"{_literal(self.bind_host)}:{self.port}"

    def allows_host(self, header: str | None) -> bool:
        """Whether a request's ``Host`` names this page: its address or a configured name, port or no port."""
        if not header:
            return False
        return header.lower() in self._accepted


def _literal(host: str) -> str:
    """``host`` as it stands in a URL: an IPv6 address in brackets, anything else as it is."""
    return f"[{host}]" if ":" in host else host
