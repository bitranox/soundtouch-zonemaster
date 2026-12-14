"""Which ``Content-Encoding`` a station may answer with: refused exactly where httpx would decode it.

A station is asked for its body unencoded, and one that compresses anyway is refused, because httpx
inflates each raw read whole before any cap sees a byte. A coding httpx does NOT decode is passed
through as it is, inflating nothing, so refusing it would silence a station for a header alone.
These hold the refusal to httpx's own decoder table, read from the installed httpx, and pin that
table against what httpx actually does with each coding.
"""

from __future__ import annotations

import httpx
import pytest

from soundtouch_zonemaster.adapters.soundtouch.source import (
    CODINGS_HTTPX_DECODES,
    EncodedAnswerError,
    codings_httpx_decodes,
    refuse_an_encoded_body,
)

_REQUEST = httpx.Request("GET", "http://stations.test/mp3")

_CANDIDATES = ("gzip", "deflate", "br", "zstd", "compress", "x-gzip", "none", "x-odd", "utf-8", "chunked", "binary")
"""Codings a server might name: the registered ones, and the bogus values servers are known to send."""


def _answer(coding: str | None) -> httpx.Response:
    """An answer with ``coding`` as its Content-Encoding (none at all for None), its body not read."""
    headers = {} if coding is None else {"Content-Encoding": coding}
    return httpx.Response(200, headers=headers, stream=httpx.ByteStream(b"not compressed"), request=_REQUEST)


def _httpx_decodes(coding: str) -> bool:
    """Whether httpx decodes a body under ``coding``: an uncompressed body then fails to decode."""
    try:
        httpx.Response(200, headers={"Content-Encoding": coding}, content=b"not compressed")
    except httpx.DecodingError:
        return True
    return False


@pytest.mark.parametrize("coding", ["gzip", "deflate", "GZIP", " deflate ", "identity, gzip", "x-odd, deflate"])
def test_a_coding_httpx_would_decode_is_refused(coding: str) -> None:
    with pytest.raises(EncodedAnswerError, match="Content-Encoding"):
        refuse_an_encoded_body(_answer(coding))


@pytest.mark.parametrize("coding", [None, "", "identity", "none", "x-odd", "utf-8", "chunked", "x-odd, identity"])
def test_a_coding_httpx_passes_through_is_read_as_plain_bytes(coding: str | None) -> None:
    refuse_an_encoded_body(_answer(coding))


def test_the_refused_codings_are_exactly_those_httpx_decodes() -> None:
    decoded = frozenset(coding for coding in _CANDIDATES if _httpx_decodes(coding))
    assert decoded >= {"gzip", "deflate"}, "httpx decodes these two in every install"
    assert CODINGS_HTTPX_DECODES is not None
    assert CODINGS_HTTPX_DECODES & frozenset(_CANDIDATES) == decoded
    assert "identity" not in CODINGS_HTTPX_DECODES, "identity is no coding at all"


def test_without_httpx_s_table_every_coding_but_identity_is_refused() -> None:
    """Should httpx move its table, nothing is passed through on a guess: the refusal widens instead."""
    assert codings_httpx_decodes(module="httpx._no_such_module") is None
    with pytest.raises(EncodedAnswerError):
        refuse_an_encoded_body(_answer("none"), decodes=None)
    refuse_an_encoded_body(_answer("identity"), decodes=None)
