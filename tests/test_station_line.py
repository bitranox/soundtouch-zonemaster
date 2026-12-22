"""The station library's published format: one line of ``stations/<cc>.jsonl``, and ``styles.json``.

The curator writes these models and the house reads them, so every test here is a promise about
the data repo: what a line holds, what it can never hold, and what a reader does with a line or a
table written by a newer curator.
"""

import json
from datetime import date
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from soundtouch_zonemaster.adapters.files import station_line
from soundtouch_zonemaster.adapters.files.station_line import (
    SLOT_IDS,
    StationRecord,
    Style,
    StyleFormatError,
    StyleTable,
    is_public_host,
    names_a_non_public_host,
    names_an_invalid_dns_host,
)
from soundtouch_zonemaster.domain.library import StationStatus

if TYPE_CHECKING:
    from collections.abc import Callable

_ID = "d1a54d2e-623e-4970-ab11-35f7b56c5ec3"


def _fields(**changes: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "id": _ID,
        "name": "Example Jazz",
        "url": "http://stream.example.org/jazz",
        "codec": "mp3",
        "bitrate": 128,
        "country": "AT",
        "styles": ["21"],
        "votes": 120,
        "homepage": "",
        "favicon": "",
        "status": "active",
        "retired_at": None,
    }
    fields.update(changes)
    return fields


def _record(**changes: object) -> StationRecord:
    return StationRecord.model_validate(_fields(**changes))


def _table(**slots: Style) -> StyleTable:
    return StyleTable(format=1, slots={slot: slots.get(f"s{slot}") for slot in SLOT_IDS})


def test_a_record_is_one_json_line_in_field_order() -> None:
    line = _record(status="retired", retired_at=date(2026, 12, 11)).line()
    assert line == (
        '{"id":"d1a54d2e-623e-4970-ab11-35f7b56c5ec3","name":"Example Jazz",'
        '"url":"http://stream.example.org/jazz","codec":"mp3","bitrate":128,"country":"AT",'
        '"styles":["21"],"votes":120,"homepage":"","favicon":"","status":"retired",'
        '"retired_at":"2026-12-11"}'
    )
    assert StationRecord.model_validate_json(line) == _record(status="retired", retired_at=date(2026, 12, 11))


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"status": "retired"}, "retired_at is set exactly when status is retired"),
        ({"retired_at": "2026-12-11"}, "retired_at is set exactly when status is retired"),
        ({"country": "at"}, "String should match pattern"),
        ({"styles": ["17"]}, "String should match pattern"),
        ({"id": "not-a-uuid"}, "String should match pattern"),
        ({"codec": "ogg"}, "Input should be 'mp3' or 'aac'"),
        ({"name": "x" * 201}, "String should have at most 200 characters"),
        ({"extra": 1}, "Extra inputs are not permitted"),
    ],
)
def test_a_record_refuses_what_the_data_repo_must_never_hold(changes: dict[str, object], fragment: str) -> None:
    with pytest.raises(ValidationError, match=fragment):
        _record(**changes)


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("Rock \x1b[31mRed\x1b[0m FM", "Rock [31mRed [0m FM"),
        ("Rock FM\nzone: every box left", "Rock FM zone: every box left"),
        ("87.8\tMix FM", "87.8 Mix FM"),
        ("Rock\r\n \x00FM\n", "Rock FM"),
        ("Rock\x9b2J\x7fFM", "Rock 2J FM"),
        ("Rock\u2028FM\u2029", "Rock FM"),
    ],
    ids=["escape sequence", "newline", "tab", "a run and an end", "C1 and DEL", "line and paragraph separator"],
)
def test_a_control_character_in_a_station_name_is_read_as_a_space(written: str, read: str) -> None:
    """A name is printed in the service's log, one line per event: an escape sequence in it would act
    on the terminal showing the journal, and a newline would forge a line of its own. The station
    stays, because real ones carry tabs and newlines in their names. Read as a line of JSON, both the
    house's way and the curator's, which reads last night's lines back and stops at one it refuses."""
    line = json.dumps(_fields(name=written))
    assert StationRecord.read_lenient(line).name == read
    assert StationRecord.model_validate_json(line).name == read


@pytest.mark.parametrize("name", ["\x1b", " \n\t "])
def test_a_station_name_of_nothing_but_control_characters_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="holds nothing but control characters"):
        _record(name=name)


@pytest.mark.parametrize(
    "name", [" Rock  FM ", "\u0420\u0430\u0434\u0438\u043e 103,7", "Family \U0001f468\u200d\U0001f469 FM"]
)
def test_a_station_name_without_control_characters_is_kept_as_written(name: str) -> None:
    assert _record(name=name).name == name


@pytest.mark.parametrize("field", ["url", "homepage", "favicon"])
@pytest.mark.parametrize("character", ["\x1b", "\n", "\x7f", "\x9b", "\u2028", "\u2029"])
def test_an_address_holding_a_control_character_is_refused(field: str, character: str) -> None:
    """The probe's log line names the address it asked, so an address is held to the same rule; one
    with such a character in it is no address anybody serves, so it is refused rather than mended."""
    with pytest.raises(ValidationError, match="http or https address with a host"):
        _record(**{field: f"http://stream.example.org/a{character}b"})


def test_the_style_table_needs_every_slot() -> None:
    slots: dict[str, Style | None] = dict.fromkeys(SLOT_IDS[:-1])
    with pytest.raises(ValidationError, match=r"must name every slot 11\.\.66 exactly once, got 35"):
        StyleTable(format=1, slots=slots)


def test_the_style_table_refuses_one_name_in_two_slots() -> None:
    jazz = Style(name="Jazz", tags=("jazz",))
    with pytest.raises(ValidationError, match="two slots carry the same style name"):
        _table(s11=jazz, s12=Style(name="jazz", tags=("swing",)))


@pytest.mark.parametrize(
    ("style", "fragment"),
    [
        ({"name": "Rock", "tags": ["Rock"]}, "tag 'Rock' must be written casefolded and stripped"),
        ({"name": "Rock", "tags": ["rock "]}, "tag 'rock ' must be written casefolded and stripped"),
        ({"name": "Rock", "tags": ["rock"], "keywords": ["Rock"]}, "keyword 'Rock' must be written casefolded"),
        ({"name": "Rock", "tags": ["rock", "rock"]}, "a tag is listed twice"),
        ({"name": "Rock", "tags": []}, "at least 1 item"),
    ],
)
def test_a_style_is_written_the_way_it_matches(style: dict[str, object], fragment: str) -> None:
    with pytest.raises(ValidationError, match=fragment):
        Style.model_validate(style)


def test_filled_slots_come_in_slot_order() -> None:
    table = _table(s21=Style(name="Jazz", tags=("jazz",)), s11=Style(name="Pop", tags=("pop",)))
    assert [slot for slot, _ in table.filled()] == ["11", "21"]


def test_status_values_are_the_data_repo_s_words() -> None:
    assert [s.value for s in StationStatus] == ["active", "retired"]


def test_a_station_line_s_status_is_the_domain_s_one_vocabulary() -> None:
    # One closed vocabulary: the line's field, the store and `library show` all name the same enum,
    # so a word added to one cannot be missing from another.
    assert StationRecord.model_fields["status"].annotation is StationStatus
    assert "StationStatus" not in station_line.__all__, "the line format exports no copy of its own"


def _styles_json(**top: object) -> str:
    slots = {**dict.fromkeys(SLOT_IDS), "11": {"name": "Pop", "tags": ["pop"]}}
    document: dict[str, object] = {"format": 1, "slots": slots}
    document.update(top)
    return json.dumps(document)


def test_a_style_table_is_written_with_its_format_first() -> None:
    dumped = json.loads(_table(s11=Style(name="Pop", tags=("pop",))).model_dump_json())
    assert next(iter(dumped)) == "format"
    assert dumped["format"] == 1


@pytest.mark.parametrize("read", [StyleTable.model_validate_json, StyleTable.read_lenient])
def test_a_style_table_of_a_format_this_reader_does_not_know_is_refused_naming_both(
    read: Callable[[str], StyleTable],
) -> None:
    with pytest.raises(StyleFormatError) as refused:
        read(_styles_json(format=2, slots="a shape format 2 might have"))
    assert (refused.value.found, refused.value.known) == (2, 1)
    assert str(refused.value) == "styles.json is format 2, and this reader knows format 1"


@pytest.mark.parametrize(("value", "said"), [(None, "names no format"), (True, "format True"), ("1", "format '1'")])
def test_a_style_table_without_a_whole_number_format_is_refused(value: object, said: str) -> None:
    text = _styles_json() if value is None else _styles_json(format=value)
    if value is None:
        text = json.dumps({k: v for k, v in json.loads(text).items() if k != "format"})
    with pytest.raises(StyleFormatError, match=said):
        StyleTable.model_validate_json(text)


def test_an_unknown_key_passes_the_lenient_reader_and_is_refused_by_the_strict_one() -> None:
    line = json.dumps({**_fields(), "language": "de"})
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        StationRecord.model_validate_json(line)
    assert StationRecord.read_lenient(line) == _record()


def test_the_lenient_reader_still_refuses_a_known_field_that_breaks_its_rule() -> None:
    line = json.dumps({**_fields(country="at"), "language": "de"})
    with pytest.raises(ValidationError, match="String should match pattern"):
        StationRecord.read_lenient(line)


def test_a_style_table_from_a_newer_curator_is_read_leniently_down_to_each_style() -> None:
    document = json.loads(_styles_json(published="2027-01-01"))
    document["slots"]["11"]["colour"] = "red"
    text = json.dumps(document)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        StyleTable.model_validate_json(text)
    table = StyleTable.read_lenient(text)
    assert [(slot, style.name) for slot, style in table.filled()] == [("11", "Pop")]


@pytest.mark.parametrize(
    "url",
    [
        "http://stream.example.org/jazz",
        "https://STREAM.example.org:8443/live?mount=a",
        "http://93.184.215.14/live",
        "http://[2606:4700:4700::1111]/live",
    ],
)
def test_a_stream_address_on_a_public_host_is_kept(url: str) -> None:
    assert _record(url=url).url == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "javascript:alert(1)",
        "data:audio/mpeg;base64,AAAA",
        "file:///etc/passwd",
        "stream.example.org/jazz",
        "ftp://stream.example.org/jazz",
        "http:///jazz",
        "http://stream.example.org:99999/jazz",
        "http://stream.example.org\\@other.example/jazz",
        "http://stream example.org/jazz",
    ],
)
def test_a_stream_address_that_is_not_http_to_a_host_is_refused(url: str) -> None:
    with pytest.raises(ValidationError, match="must be an http or https address with a host"):
        _record(url=url)


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "192.0.2.3",
        "198.51.100.9",
        "203.0.113.20",
        "100.64.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.251",
        "240.0.0.1",
        "[::1]",
        "[::]",
        "[fe80::1]",
        "[2001:db8::1]",
        "[ff02::1]",
        "[::ffff:127.0.0.1]",
        "[::ffff:192.0.2.1]",
        "2130706433",
        "0x7f.1",
        "127.1",
        "0177.0.0.1",
        "127.0.0.1.",
        "localhost",
        "LOCALHOST.",
        "radio.localhost",
        "\uff11\uff12\uff17.0.0.1",  # full-width digits: not ASCII, so not judged
    ],
)
def test_a_stream_address_on_a_non_public_host_is_refused(host: str) -> None:
    url = f"http://{host}:8000/live"
    assert names_a_non_public_host(url)
    with pytest.raises(ValidationError, match="non-public host"):
        _record(url=url)


@pytest.mark.parametrize(
    "url", ["http://stream.example.org/jazz", "http://93.184.215.14/", "https://cafe.be/", "http://10.example/"]
)
def test_a_public_address_or_a_dns_name_is_left_to_the_connect_check(url: str) -> None:
    assert not names_a_non_public_host(url)


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("a..b.example.com", id="an-empty-label"),
        pytest.param(".example.com", id="an-empty-first-label"),
        pytest.param("example.com..", id="two-trailing-dots"),
        pytest.param("x" * 64 + ".example.com", id="a-label-of-64"),
        pytest.param(".".join(["x" * 63] * 3 + ["x" * 62]), id="a-name-of-254"),
    ],
)
def test_a_host_that_is_no_valid_dns_name_is_named_invalid(host: str) -> None:
    assert names_an_invalid_dns_host(f"http://{host}/live")


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("http://stream.example.org/jazz", id="a-name"),
        pytest.param("http://stream.example.org./jazz", id="one-trailing-dot"),
        pytest.param("http://" + "x" * 63 + ".example.com/", id="a-label-of-63"),
        pytest.param("http://" + ".".join(["x" * 63] * 3 + ["x" * 61]) + "/", id="a-name-of-253"),
        pytest.param("http://93.184.215.14:8000/", id="an-ipv4-address"),
        pytest.param("http://[2001:db8::1]/", id="an-ipv6-address"),
        pytest.param("javascript:alert(1)", id="no-http-address-is-not-this-question"),
    ],
)
def test_a_valid_dns_name_or_an_address_is_not_named_invalid(url: str) -> None:
    assert not names_an_invalid_dns_host(url)


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.215.14", True),
        ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", True),
        ("127.0.0.1", False),
        ("192.0.2.3", False),
        ("::1", False),
        ("::ffff:192.0.2.3", False),
        ("fe80::1%eth0", False),
        ("224.0.0.1", False),
        ("0.0.0.0", False),
    ],
)
def test_a_resolved_address_is_judged_by_the_same_rule_as_a_literal_host(address: str, public: bool) -> None:
    """The stream check judges every address a name resolves to with this, in each form getaddrinfo gives."""
    assert is_public_host(address) is public


@pytest.mark.parametrize("field", ["homepage", "favicon"])
@pytest.mark.parametrize("value", ["", "https://example.org/", "http://192.0.2.1/logo.png"])
def test_a_homepage_or_favicon_is_empty_or_any_http_address(field: str, value: str) -> None:
    assert getattr(_record(**{field: value}), field) == value


@pytest.mark.parametrize("field", ["homepage", "favicon"])
@pytest.mark.parametrize(
    "value", ["javascript:alert(1)", "data:image/png;base64,AAAA", "file:///etc/passwd", "example.org", "https://"]
)
def test_a_homepage_or_favicon_that_is_not_an_http_address_is_refused(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match="must be empty or an http or https address with a host"):
        _record(**{field: value})
