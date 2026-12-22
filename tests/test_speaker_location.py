"""What a speaker is handed as a station's ``location``: a station document, never a raw stream.

A box FETCHES the location of a ``LOCAL_INTERNET_RADIO`` ContentItem and expects a small station
document there. Handed an endless audio stream it reads it to the end that never comes: measured
2026-12-21, a zone slave held one HTTPS connection to the station per join, its player grew by
2.6 MB a minute and the box ran out of its 122 MB and rebooted.
"""

import base64
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from soundtouch_zonemaster.domain.station import speaker_location


def _document(location: str) -> dict[str, str]:
    """The JSON a ``/station?data=`` location carries, read back the way a decoder reads it."""
    assert location.startswith("/station?data="), f"not wrapped as a station document: {location}"
    blob = parse_qs(urlsplit(location).query)["data"][0]
    decoded: dict[str, str] = json.loads(base64.b64decode(blob, validate=True))
    return decoded


def test_a_stream_url_is_wrapped_as_a_station_document() -> None:
    location = speaker_location("https://radio.example/live.mp3", name="Radio Eins", stream_only=True)
    assert location.startswith("/station?data=")
    assert _document(location) == {"name": "Radio Eins", "imageUrl": "", "streamUrl": "https://radio.example/live.mp3"}


def test_the_document_matches_aftertouch_byte_for_byte() -> None:
    """The decloud skill's orion_location (a port of AfterTouch's BuildOrionLocation) for the same input."""
    assert speaker_location("https://web.stream.superfly.fm/superfly-live", name="Superfly FM", stream_only=True) == (
        "/station?data=eyJuYW1lIjoiU3VwZXJmbHkgRk0iLCJpbWFnZVVybCI6IiIsInN0cmVhbVVybCI6Imh0dHBzOi8vd2ViLnN0cmVh"
        "bS5zdXBlcmZseS5mbS9zdXBlcmZseS1saXZlIn0%3D"
    )


def test_a_name_with_umlauts_and_html_characters_survives() -> None:
    name = chr(0xD6) + "3 <HQ> & mehr"
    location = speaker_location("https://orf.example/oe3?a=1&b=2", name=name, stream_only=True)
    assert _document(location)["name"] == name
    assert _document(location)["streamUrl"] == "https://orf.example/oe3?a=1&b=2"


@pytest.mark.parametrize(
    "already",
    [
        "/station?data=eyJuYW1lIjoiT3Jpb24ifQ%3D%3D",
        "/station",
        "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=eyJ9",
        "http://192.0.2.10:8000/custom/v1/playback/eyJ9",
    ],
)
def test_a_location_that_is_already_a_station_document_is_left_alone(already: str) -> None:
    assert speaker_location(already, name="x", stream_only=False) == already


@pytest.mark.parametrize(
    "stream",
    ["/stations?x=1", "http://192.0.2.10:8000/station.mp3", "http://192.0.2.36:8000/mpd"],
)
def test_lookalikes_and_the_house_s_own_mpd_stream_are_wrapped(stream: str) -> None:
    assert _document(speaker_location(stream, name="x", stream_only=False))["streamUrl"] == stream


@pytest.mark.parametrize(
    "stream",
    [
        "https://radio.example/live/station",
        "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station",
        "http://192.0.2.10:8000/elsewhere/core02/svc-bmx-adapter-orion/prod/orion/station?data=eyJ9",
        "http://192.0.2.10:8000/a/custom/v1/playback/eyJ9",
    ],
)
def test_a_house_url_shaped_only_partly_like_a_document_is_wrapped(stream: str) -> None:
    """Only the exact document forms pass: a path that merely ENDS in /station, or holds the playback path."""
    assert _document(speaker_location(stream, name="x", stream_only=False))["streamUrl"] == stream


@pytest.mark.parametrize(
    "document",
    [
        "/station?data=eyJuYW1lIjoiT3Jpb24ifQ%3D%3D",
        "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=eyJ9",
        "http://192.0.2.10:8000/custom/v1/playback/eyJ9",
    ],
)
def test_a_known_stream_is_wrapped_whatever_its_shape(document: str) -> None:
    """A library station or the house's MPD stream is a stream by where it came from, not by how it looks."""
    assert _document(speaker_location(document, name="x", stream_only=True))["streamUrl"] == document
