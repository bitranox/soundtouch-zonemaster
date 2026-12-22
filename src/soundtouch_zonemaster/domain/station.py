"""A station to play, and the one way to read one out of a ``<ContentItem>``.

Both records are the vocabulary the rest of the program speaks about "what is playing": a preset
read off a speaker, a slave's select and :meth:`ZoneMaster.play` all name a
:class:`StationRequest`, and what comes back once the master has registered it is a
:class:`Station`. Fetching one, and the URL resolution that turns a playlist into a stream, are the
source adapter's (``adapters/soundtouch/source.py``).

The two records were already frozen dataclasses in the archive, so nothing here is converted - only
moved out of the adapter that happened to define them.

:func:`station_request_from` is the RULE a ContentItem is read by, and it is here rather than in an
adapter because BOTH halves that ``master`` split into apply it: the zone master when a slave
selects something, and the speaker HTTP helper when a preset is read off a box. What the document
SAYS is read by the adapter that owns the parser (``adapters/soundtouch/xmlmodels.station_request``),
because the document is XML and arrives from the LAN; what it MEANS is decided here.
"""

import base64
import json
from dataclasses import dataclass
from urllib.parse import parse_qs, quote_plus, urlsplit

__all__ = [
    "ORION_ADAPTER_PATH",
    "ORION_ADAPTER_STATION_PATH",
    "ORION_STATION_PATH",
    "Station",
    "StationRequest",
    "is_relative_orion_location",
    "speaker_location",
    "station_request_from",
]

ORION_STATION_PATH = "/station"
"""The one path a location may name RELATIVE to the service's Orion adapter.

AfterTouch writes a preset as ``/station?data=<query-escaped base64 of {name, imageUrl,
streamUrl}>`` and the speaker completes it by prepending the ``LOCAL_INTERNET_RADIO`` base URL
from its service registry. The absolute spelling, that base plus this path, names the same
station; the legacy ``/custom/v1/playback/<b64>`` form is absolute too.
"""


@dataclass(frozen=True)
class StationRequest:
    """A station to play, before the master gives it a ``url_id``.

    Exactly what a speaker preset or a slave's select names, and what :meth:`ZoneMaster.play`
    takes. Named fields rather than three loose strings, because all three are ``str`` and no
    checker can tell the URL from the name once they are positional.
    """

    playback_url: str
    name: str
    content_item_xml: str
    public_only: bool = False
    """Fetch it only from public addresses, through the guard (``adapters/netguard.py``).

    True for a station from the library, whose address came from a public catalogue; False for a
    house channel or a speaker's preset, which may name the house's own music daemon on the LAN.
    """


@dataclass(frozen=True)
class Station:
    """One selected station: the local-service playback URL and the ContentItem the speakers use."""

    url_id: int
    playback_url: str
    name: str
    content_item_xml: str  # the <ContentItem ...>...</ContentItem> exactly as a speaker stores it
    public_only: bool = False
    """As :attr:`StationRequest.public_only`: the request's, carried for as long as the station plays."""

    def as_request(self) -> StationRequest:
        """This station as the request that would start it again, without its ``url_id``."""
        return StationRequest(
            playback_url=self.playback_url,
            name=self.name,
            content_item_xml=self.content_item_xml,
            public_only=self.public_only,
        )


def station_request_from(*, location: str | None, name: str | None, content_item_xml: str) -> StationRequest | None:
    """What a ``<ContentItem>``'s two values mean: a station to play, or nothing at all.

    The one place this decision is made. A slave's select and a speaker's preset carry the same
    element and were read separately once, which is how they came to disagree about what an item
    with no ``itemName`` is called: it is called by its URL.

    ``None`` rather than a raise when there is no location, because the two callers answer that
    differently - a select from a slave is logged and ignored, a preset that cannot be played ends
    the run. An EMPTY location counts as none: it names nothing to fetch.

    Both values arrive as the characters they stand for, the parser having resolved what the
    document escaped, so nothing is unescaped a second time here. The document itself is kept
    verbatim, because it is what a speaker is handed to play the station again.
    """
    if not location:
        return None
    return StationRequest(
        playback_url=location,
        name=name if name else location,
        content_item_xml=content_item_xml,
    )


def is_relative_orion_location(location: str) -> bool:
    """Whether ``location`` is the relative Orion form, which only a base URL makes fetchable.

    AfterTouch's own rule (``RelativeOrionLocation``): exactly :data:`ORION_STATION_PATH`, bare or
    followed by a query. ``/stations``, ``/station/x`` and ``/station#x`` are other paths, and a
    base prepended to one of them would name something the Orion adapter never served.
    """
    if not location.startswith(ORION_STATION_PATH):
        return False
    rest = location[len(ORION_STATION_PATH) :]
    return not rest or rest.startswith("?")


_LEGACY_PLAYBACK_PATH = "/custom/v1/playback/"
"""The older absolute station-document form, still stored on some speakers' presets."""

ORION_ADAPTER_PATH = "/core02/svc-bmx-adapter-orion/prod/orion"
"""Where AfterTouch serves its Orion adapter under the service base, as its own registry names it."""

ORION_ADAPTER_STATION_PATH = ORION_ADAPTER_PATH + ORION_STATION_PATH
"""The path of the absolute Orion form: the adapter's base plus :data:`ORION_STATION_PATH`."""


def _is_a_station_document(url: str) -> bool:
    """Whether a house channel's ``url`` is one of the exact station-document forms a box fetches."""
    if is_relative_orion_location(url):
        return True
    parts = urlsplit(url)
    if parts.path == ORION_ADAPTER_STATION_PATH:
        return "data" in parse_qs(parts.query)
    return parts.path.startswith(_LEGACY_PLAYBACK_PATH)


_GO_JSON_ESCAPES = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026", chr(0x2028): "\\u2028", chr(0x2029): "\\u2029"}
"""What Go's ``json.Marshal`` escapes beyond JSON itself, so the document matches AfterTouch's bytes."""


def speaker_location(url: str, *, name: str, stream_only: bool) -> str:
    """``url`` as a speaker may be handed it in a ``LOCAL_INTERNET_RADIO`` ContentItem.

    A speaker FETCHES that location and expects a small station document naming the stream, the
    way a preset stores it. Handed the stream itself it reads audio where it expected a document,
    and never reaches the end: measured 2026-12-21, a zone slave opened one connection to the
    station per join and held them all, its player grew by 2.6 MB a minute, and the box ran out of
    memory and rebooted. So a stream URL - a library station's, or the house's own MPD stream - is
    wrapped as the relative ``/station?data=...`` AfterTouch writes (``BuildOrionLocation``: Go's
    JSON escaping and field order, standard base64 with padding, query-escaped), which the speaker
    completes against its own registry.

    ``stream_only`` is what the caller KNOWS about where the url came from: a library station and
    the house's own MPD stream are streams, so they are wrapped whatever their shape - a stream
    whose path happens to look like a document would otherwise reach a box raw. Only a house radio
    channel may already be a station document (one seeded from a box's preset), and it goes out
    unchanged only in one of the exact forms: the relative ``/station`` form, an absolute url whose
    path is exactly :data:`ORION_ADAPTER_STATION_PATH` and which carries a ``data=`` query, or the
    legacy ``/custom/v1/playback/`` path at the root. A path that merely ends in ``/station`` or
    holds the playback path further down is wrapped.
    """
    if not stream_only and _is_a_station_document(url):
        return url
    payload = json.dumps({"name": name, "imageUrl": "", "streamUrl": url}, separators=(",", ":"), ensure_ascii=False)
    for char, escaped in _GO_JSON_ESCAPES.items():
        payload = payload.replace(char, escaped)
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    return f"{ORION_STATION_PATH}?data={quote_plus(encoded, safe='')}"
