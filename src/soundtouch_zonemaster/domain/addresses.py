"""Which hosts the house may be sent to, judged on the text of an address alone.

The station library's line format, the curator that writes it and the checker that probes it all
ask these questions, and the house's library asks them again when it plays a station. They live
here, below every one of them, so there is one copy of each rule and no two readers can judge the
same address two ways. Nothing here resolves a name: a DNS name is judged where it is resolved, at
connect, address by address, with :func:`is_public_host`.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from typing import Final
from urllib.parse import urlsplit

__all__ = [
    "http_host",
    "is_a_usable_port",
    "is_public_host",
    "names_a_home_network_host",
    "names_a_non_public_host",
    "names_an_invalid_dns_host",
]

_UNSAFE_IN_ADDRESS: Final = re.compile(r"[\x00-\x20\x7f\\]")
# A backslash or a space ends the authority for one URL parser and not for another, so the host
# judged here could differ from the host httpx connects to; no station address needs either.
_NUMERIC_LABEL: Final = re.compile(r"0[xX][0-9a-fA-F]*|[0-9]+")
_INET_ATON_PARTS: Final = 4
# The labels inet_aton reads as an address ("2130706433", "0x7f.1", "127.1", "0177.0.0.1"):
# httpx passes such a host through unchanged and the system resolver answers it as an address,
# which ipaddress does not parse. A DNS name never ends in an all-numeric label.
_PORTS: Final = range(1, 65536)
"""The TCP ports a connection can be made to. httpx reads any number as a port, and asyncio's
connect raises ``OverflowError`` (not an ``OSError``) for one past 65535."""
_MAX_DNS_LABEL: Final = 63
_MAX_DNS_NAME: Final = 253
"""RFC 1035 section 2.3.4: 63 octets a label, and 255 a name on the wire, which is 253 written out."""


def http_host(address: str) -> str | None:
    """The host an http or https address names, lower case and without a trailing dot; None when it names none."""
    if _UNSAFE_IN_ADDRESS.search(address):
        return None
    try:
        parts = urlsplit(address)
        _ = parts.port  # raises for a port that is not a number in range
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    return parts.hostname.removesuffix(".")


def is_a_usable_port(port: int) -> bool:
    """Whether a TCP connection can be made to ``port``: 1 to 65535."""
    return port in _PORTS


def is_public_host(host: str) -> bool:
    """Whether the house may be sent to ``host``, a name or a literal address: nothing private, local or special.

    A DNS name is public here unless it is ``localhost`` or a numeric spelling of an address; what it
    resolves to is judged by whoever resolves it, address by address, with this same function.
    """
    if host == "localhost" or host.endswith(".localhost"):
        return False
    if not host.isascii():
        # Unicode normalisation can turn such a host into an ASCII one this check never saw
        # (full-width digits read as an address), and a stream host is ASCII in practice: refuse
        # what cannot be judged the way the connecting client will read it.
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        return not (len(labels) <= _INET_ATON_PARTS and all(_NUMERIC_LABEL.fullmatch(label) for label in labels))
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        # 3.12.15 and 3.15 already judge ::ffff:a.b.c.d by its IPv4 part; earlier patch releases the
        # floor admits judged the mapped range as a whole. Unwrapping gives every one the same verdict.
        address = address.ipv4_mapped
    refused = (
        address.is_private,
        address.is_loopback,
        address.is_link_local,
        address.is_multicast,
        address.is_unspecified,
        address.is_reserved,
        not address.is_global,
    )
    return not any(refused)


def names_a_non_public_host(address: str) -> bool:
    """Whether ``address`` is http or https to a literal non-public address, a numeric spelling of one, or localhost.

    A DNS name is not judged here (it is resolved at connect), and an address that is not http or
    https to a host at all is not this question's: both answer False.
    """
    host = http_host(address)
    return host is not None and not is_public_host(host)


_HOME_NETWORK_SUFFIXES: Final = ("localhost", "local", "lan", "internal", "home.arpa")
"""Names that only mean something inside one network: RFC 6761 ``localhost``, mDNS ``.local``, RFC 8375
``home.arpa``, and the ``.lan`` and ``.internal`` that home routers and private zones hand out."""


def names_a_home_network_host(address: str) -> bool:
    """Whether ``address`` is http or https to a host only someone's own network can reach, judged on the text.

    That is a literal address that is not global (private, loopback, link-local, unspecified,
    reserved, an IPv4-mapped one of these, or a numeric spelling a browser reads as one), or a name
    that is ``localhost`` or ends in one of ``_HOME_NETWORK_SUFFIXES``, in any case and with or
    without the trailing dot. The host is NFKC-normalised first, as a browser maps it, so full-width
    digits are judged as the address they spell. Nothing is resolved: a public name that resolves to
    a private address is not caught. An address that is not http or https to a host answers False.
    """
    host = http_host(address)
    if host is None:
        return False
    name = unicodedata.normalize("NFKC", host).casefold().rstrip(".")
    if any(name == suffix or name.endswith(f".{suffix}") for suffix in _HOME_NETWORK_SUFFIXES):
        return True
    # A non-ASCII name that stays non-ASCII is an internationalised DNS name, never an address.
    return name.isascii() and not is_public_host(name)


def names_an_invalid_dns_host(address: str) -> bool:
    """Whether ``address`` is http or https to a host no resolver can ask for: an empty label, or one too long.

    The system resolver refuses such a name before it asks anybody (``getaddrinfo`` raises
    ``UnicodeError``), so a station holding one can never play. A literal address passes the same
    test (an IPv6 address has no dot, an IPv4 address four short labels), and an address that is not
    http or https to a host at all is not this question's: it answers False. Not a rule of
    ``StreamAddress``: the line format leaves DNS names to the connect.
    """
    host = http_host(address)
    if host is None:
        return False
    labels = host.split(".")
    return len(host) > _MAX_DNS_NAME or any(not label or len(label) > _MAX_DNS_LABEL for label in labels)
