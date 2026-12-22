"""The station library's published format: one line of ``stations/<cc>.jsonl``, and ``styles.json``.

The data repo is written by the curator (``tools/curate_stations.py``) and read by the house's
updater (M2). Both parse these models, so the two cannot drift: a field the curator writes is a
field the house knows, checked by the same rules.

**Two ways to read one model.** The curator writes a line and reads it back STRICTLY
(``model_validate_json``): an unknown key is refused, because it can only mean the curator wrote
something it does not know. The house reads with ``read_lenient``, which drops keys it does not
know before validating, so a line or a table from a newer curator that ADDS a field still reads; a
known field breaking its rule is refused either way. ``styles.json`` carries ``format``, and a
format this reader does not know is refused with ``StyleFormatError`` rather than read as if it
were this one: a change of shape bumps it, an added field does not.

**Names.** A station's name is printed in the service's log and on a terminal, so a control character
in one is read as a space (``_printable_name``): an escape sequence would act on the terminal and a
newline would forge a log line. It is mended rather than refused because real stations carry tabs
and newlines in their names, and because the curator reads its own earlier lines back and stops at
one it cannot read.

**Addresses.** ``url`` is fetched by the house, so it is an http or https address whose host is not
a literal private, loopback, link-local, multicast, unspecified or reserved address, nor
``localhost``. A DNS name is judged where it is resolved, at connect; what is refused here is what
the line itself says. ``homepage`` and ``favicon`` are only shown, so they are empty or any http or
https address with a host: what they keep out is ``javascript:``, ``data:`` and ``file:``. The
curator leaves a homepage or favicon on a home-network host empty when it writes a line
(``names_a_home_network_host``); the line format does not refuse one, so a line written before that
rule still reads.
"""

import re
from datetime import date
from typing import TYPE_CHECKING, Annotated, Final, Self, cast

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationInfo, model_validator

# Codec and StationStatus are imported at RUNTIME, not under TYPE_CHECKING: pydantic resolves a
# model's annotations when the model is built, so a type it cannot see leaves the model undefined.
from ...domain.addresses import (
    http_host,
    is_public_host,
    names_a_home_network_host,
    names_a_non_public_host,
    names_an_invalid_dns_host,
)
from ...domain.enums import Codec
from ...domain.library import MAX_VOTES, StationStatus

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = [
    "SLOT_IDS",
    "STYLES_FORMAT",
    "CountryCode",
    "SlotId",
    "StationId",
    "StationName",
    "StationRecord",
    "StreamAddress",
    "Style",
    "StyleFormatError",
    "StyleTable",
    "WebAddress",
    "is_public_host",
    "is_web_address",
    "names_a_home_network_host",
    "names_a_non_public_host",
    "names_an_invalid_dns_host",
]

SLOT_IDS: Final = tuple(f"{row}{col}" for row in "123456" for col in "123456")
"""The 36 style slots, ``11`` to ``66``: two digits a remote can dial, each 1 to 6 (a box has six presets)."""

STYLES_FORMAT: Final = 1
"""The ``styles.json`` format this code writes and reads."""

_LENIENT: Final = "lenient"
"""The validation-context key ``read_lenient`` sets; nested models see the same context."""

_MAX_ADDRESS: Final = 2048

_CONTROL_RUN: Final = re.compile(r" *[\x00-\x1f\x7f-\x9f\u2028\u2029][ \x00-\x1f\x7f-\x9f\u2028\u2029]*")
"""Control characters (Unicode ``Cc``: C0, DEL and C1) and the two Unicode line separators, with the
spaces around them."""


class StyleFormatError(Exception):
    """``styles.json`` is in a format this reader does not know.

    Not a ``ValueError``: pydantic would fold one into a ``ValidationError`` about a field, and this
    is a statement about the whole document that a caller must be able to tell apart.
    """

    def __init__(self, found: object, known: int = STYLES_FORMAT) -> None:
        self.found = found
        self.known = known
        if found is None:
            message = f"styles.json names no format, and this reader knows format {known}"
        else:
            message = f"styles.json is format {found!r}, and this reader knows format {known}"
        super().__init__(message)


def _printable_name(value: str) -> str:
    """``value`` with every run of control characters as one space, and none at the ends such a run made.

    A name without one is returned exactly as written, so a line nobody has to mend stays the same bytes.
    """
    if _CONTROL_RUN.search(value) is None:
        return value
    mended = _CONTROL_RUN.sub(" ", value).strip(" ")
    if not mended:
        message = "holds nothing but control characters"
        raise ValueError(message)
    return mended


def _stream_address(value: str) -> str:
    host = http_host(value)
    if host is None:
        message = "must be an http or https address with a host"
        raise ValueError(message)
    if not is_public_host(host):
        message = f"names a non-public host ({host!r}): the house fetches it, so it must be public"
        raise ValueError(message)
    return value


def is_web_address(value: str) -> bool:
    """Whether ``value`` may stand as a ``homepage`` or ``favicon``: empty, or http or https to a host."""
    return not value or http_host(value) is not None


def _web_address(value: str) -> str:
    if not is_web_address(value):
        message = "must be empty or an http or https address with a host"
        raise ValueError(message)
    return value


SlotId = Annotated[str, StringConstraints(pattern=r"^[1-6][1-6]$")]
CountryCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
StationId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
StationName = Annotated[str, StringConstraints(min_length=1, max_length=200), AfterValidator(_printable_name)]
"""A station's name as it may be printed: control characters read as a space (``_printable_name``)."""
StreamAddress = Annotated[str, StringConstraints(max_length=_MAX_ADDRESS), AfterValidator(_stream_address)]
"""An address the house fetches: http or https, to a host that is not a literal non-public address."""
WebAddress = Annotated[str, StringConstraints(max_length=_MAX_ADDRESS), AfterValidator(_web_address)]
"""An address only shown to a person: empty, or http or https to any host."""
_Word = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class _Published(BaseModel):
    """What every document of the data repo shares: frozen, strict, and a lenient reader for the house."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_unknown_keys_when_lenient(cls, data: object, info: ValidationInfo) -> object:
        context = cast("dict[str, object] | None", info.context)
        if not (context and context.get(_LENIENT)) or not isinstance(data, dict):
            return data
        mapping = cast("dict[str, object]", data)
        return {key: value for key, value in mapping.items() if key in cls.model_fields}

    @classmethod
    def read_lenient(cls, text: str) -> Self:
        """``text`` as this model, ignoring keys this version does not know, at every level of nesting."""
        return cls.model_validate_json(text, context={_LENIENT: True})


class StationRecord(_Published):
    """One line of ``stations/<cc>.jsonl``. Field order is the line's key order.

    ``cache_strings=False``: pydantic's JSON parser otherwise keeps every distinct string it has
    seen, so reading tens of thousands of lines one at a time still grew with the count (measured:
    1.2 MB peak at 10,000 lines against 0.3 MB at 1,000).
    """

    model_config = ConfigDict(cache_strings=False)

    id: StationId
    """radio-browser's ``stationuuid``: the identity a house's permanent number is attached to."""
    name: StationName
    url: StreamAddress
    """The station's own address (it may be a playlist); the house resolves it the way the check did."""
    codec: Codec
    """What the stream check FOUND in the bytes, not what radio-browser claims."""
    bitrate: int = Field(ge=0, le=10_000)
    country: CountryCode
    styles: tuple[SlotId, ...]
    votes: int = Field(ge=0, le=MAX_VOTES)
    """Bounded by what the house's station table holds (``MAX_VOTES``), so a line past it is a bad line."""
    homepage: WebAddress = ""
    favicon: WebAddress = ""
    status: StationStatus
    retired_at: date | None

    @model_validator(mode="after")
    def _retired_at_belongs_to_retired(self) -> Self:
        if (self.status is StationStatus.RETIRED) != (self.retired_at is not None):
            message = "retired_at is set exactly when status is retired"
            raise ValueError(message)
        return self

    def line(self) -> str:
        """The record as one JSON line, without the newline."""
        return self.model_dump_json()


class Style(_Published):
    """One style shelf: its name, the radio-browser tags it takes, and the words in a name it takes.

    Tags and keywords are stored the way they are compared - casefolded and stripped - so the file
    reads exactly as it matches.
    """

    name: _Word
    tags: tuple[_Word, ...] = Field(min_length=1)
    keywords: tuple[_Word, ...] = ()

    @model_validator(mode="after")
    def _normalised_and_unique(self) -> Self:
        for kind, words in (("tag", self.tags), ("keyword", self.keywords)):
            for word in words:
                if word != word.strip().casefold():
                    message = f"{self.name}: {kind} {word!r} must be written casefolded and stripped"
                    raise ValueError(message)
            if len(set(words)) != len(words):
                message = f"{self.name}: a {kind} is listed twice"
                raise ValueError(message)
        return self


class StyleTable(_Published):
    """``styles.json``: its format, and all 36 slots, each a style or ``null`` for a free one."""

    format: int
    slots: dict[SlotId, Style | None]

    @model_validator(mode="before")
    @classmethod
    def _a_format_this_reader_knows(cls, data: object) -> object:
        # Before anything else: a document of another format may have another shape entirely, and
        # its field errors would hide the one fact that matters.
        if not isinstance(data, dict):
            return data
        document = cast("dict[str, object]", data)
        found = document.get("format")
        if type(found) is not int or found != STYLES_FORMAT:
            raise StyleFormatError(found)
        return document

    @model_validator(mode="after")
    def _all_slots_and_unique_names(self) -> Self:
        if tuple(sorted(self.slots)) != SLOT_IDS:
            message = f"styles.json must name every slot 11..66 exactly once, got {len(self.slots)}"
            raise ValueError(message)
        names = [style.name.casefold() for style in self.slots.values() if style is not None]
        if len(set(names)) != len(names):
            message = "two slots carry the same style name"
            raise ValueError(message)
        return self

    def filled(self) -> Iterator[tuple[str, Style]]:
        """Every slot holding a style, in slot order."""
        for slot in SLOT_IDS:
            style = self.slots[slot]
            if style is not None:
                yield slot, style
