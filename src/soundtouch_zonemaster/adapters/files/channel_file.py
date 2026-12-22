"""Reading and writing the house's channel list, in a file a person can read and repair.

This is the document ``channels export`` writes and ``channels import`` reads, and its models are
the ones ``house_channels`` checks every stored row with. An unusable document REFUSES rather than
reading as an empty list: the channel list is the only copy of something a person built, and
reading it as empty would let the very next save overwrite it with nothing.

A service that will not start is a service somebody fixes. One that silently empties the house's
channels is one nobody notices until a room goes quiet.

**The two rules are checked per FIELD, by the domain's own functions.** A person hand-edits this
file, so a document can be wrong in several ways at once, and the count in
``unusable (N problem(s))`` is what tells them how many. A model validator building a
:class:`Channel` and letting its ``__post_init__`` raise would collapse a channel's two problems
into one; two field validators calling :func:`a_number_a_key_can_press` and
:func:`a_url_the_master_can_fetch` keep the count and keep the rule in one place.
"""

from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from ...domain.channellist import (
    Channel,
    ChannelList,
    a_number_a_key_can_press,
    a_url_the_master_can_fetch,
)

# ChannelKind and ChannelEnd are imported at RUNTIME, not under TYPE_CHECKING: pydantic resolves a model's
# annotations when the model is built, so a type it cannot see leaves ChannelDocument undefined
# and every construction raises PydanticUserError rather than anything to do with the document.
from ...domain.enums import ChannelEnd, ChannelKind
from ...domain.library import printable_station_name
from .atomicfile import write_atomic

if TYPE_CHECKING:
    from pathlib import Path

    from ...domain.logfn import LogFn

__all__ = [
    "ChannelDocument",
    "ChannelFileError",
    "ChannelListDocument",
    "channels_json",
    "parse_channels",
    "save_channels",
]


class ChannelDocument(BaseModel):
    """One channel as the file holds it, mapped to and from :class:`Channel`."""

    model_config = ConfigDict(frozen=True)

    number: str
    name: str
    kind: ChannelKind
    url: str
    mpd_entry: str = ""
    mpd_directory: str = ""
    in_rotation: bool = True
    end: ChannelEnd = ChannelEnd.WRAP

    @field_validator("number")
    @classmethod
    def _a_number_a_key_can_press(cls, value: str) -> str:
        return a_number_a_key_can_press(value)

    @field_validator("name")
    @classmethod
    def _a_name_that_can_be_logged(cls, value: str) -> str:
        """Mended, not refused: the stored rows are read through this too, and a control character in
        a name is no reason for a house not to start. One that leaves nothing is ``to_channel``'s."""
        return printable_station_name(value)

    @field_validator("url")
    @classmethod
    def _something_the_master_can_fetch(cls, value: str) -> str:
        return a_url_the_master_can_fetch(value)

    # The one rule here that is NOT per field, and it cannot be: it is about kind, playlist,
    # directory and end TOGETHER. It is the record's own rule, reached by building the record, so
    # it is written once and the two cannot drift. It does not cost the problem count the module
    # docstring protects - a model validator in "after" mode runs only once every field validator
    # has passed, so a channel already wrong in two field ways still reports 2, and this can only
    # ever add a problem to a channel that had none.
    @model_validator(mode="after")
    def _the_source_fits_the_kind(self) -> ChannelDocument:
        self.to_channel()
        return self

    # Both directions go field by field WITHOUT naming the fields. Written out by hand, a field
    # one of them forgot was dropped silently: the channel came back with the default, and
    # nothing raised anywhere. Now a field the RECORD lacks raises on the first load; one the
    # DOCUMENT lacks is still ignored on the way in, which is what the round-trip tests are for.
    @classmethod
    def of(cls, channel: Channel) -> ChannelDocument:
        return cls(**asdict(channel))

    def to_channel(self) -> Channel:
        """The channel this row describes, named by its number when it has no name that can be shown.

        A station of the library falls back to its id for the same reason (``stored_station_name``):
        an empty name says nothing in the log, on a speaker's display or on the page.
        """
        channel = Channel(**self.model_dump())
        return channel if channel.name else replace(channel, name=channel.number)


class ChannelListDocument(BaseModel):
    """The channel file itself: the ``channels`` array and nothing else."""

    model_config = ConfigDict(frozen=True)

    channels: tuple[ChannelDocument, ...]
    """Required: an object without it is some other document (an error envelope, a misspelled key),
    and a default would import that as a list of nothing. A house with no channels says ``[]``."""

    @classmethod
    def of(cls, channels: ChannelList) -> ChannelListDocument:
        return cls(channels=tuple(ChannelDocument.of(one) for one in channels.channels))

    def to_channel_list(self) -> ChannelList:
        return ChannelList(channels=tuple(one.to_channel() for one in self.channels))


class ChannelFileError(RuntimeError):
    """The document is not a channel list, in any of the ways that can happen.

    One error for all of them, for the reason :class:`~soundtouch_zonemaster.application.errors.RegistryError`
    gives:
    the caller's useful reaction is the same in every case, while the person reading the log still
    needs to tell "it is not JSON" from "it names a number no key can press".
    """


def parse_channels(data: bytes, *, origin: str, log: LogFn) -> ChannelList:
    """Read a channel-list document from its bytes, or REFUSE naming ``origin``.

    The channel list is the only copy of something a person built, and reading an unusable one as
    empty would let the very next save overwrite it with nothing. An import that refuses is one
    somebody fixes. One that silently empties the house's channels is one nobody notices until a
    room goes quiet.

    It takes bytes, never a path: whoever is at the other end of a file or a pipe decides how long
    reading it takes, so the command line has read it (bounded) before the store is opened.

    The bytes are decoded as ``utf-8-sig`` rather than ``utf-8``, which is the same codec plus one
    rule: a leading byte order mark belongs to the encoding and not to the document. Windows writes
    that mark when it saves "UTF-8 with BOM", and this is the file most likely to have been edited
    by hand from there, because it is the only copy of something a person built - so without the
    rule three invisible bytes refuse a list that is in fact perfectly good.
    """
    try:
        written = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # Bytes that are not UTF-8 are one of the ways this file can be unreadable, and the
        # refusal was already right - what was missing is the PATH. A raw UnicodeDecodeError
        # leaves the one person who has to repair the list with a traceback that never says
        # which file it was.
        raise ChannelFileError(f"{origin}: could not be read ({type(exc).__name__})") from exc
    try:
        parsed = ChannelListDocument.model_validate_json(written)
    except ValidationError as exc:
        raise ChannelFileError(f"{origin}: unusable ({exc.error_count()} problem(s))") from exc
    channels = parsed.to_channel_list()
    if nameless := ", ".join(one.number for one in parsed.channels if not one.name):
        log("channels", f"{origin}: channel {nameless}: no name that can be shown, named by its number")
    log("channels", f"{origin}: {len(channels.channels)} channel(s)")
    return channels


def channels_json(channels: ChannelList) -> str:
    """The channel list as the document a person reads and repairs, and the export writes.

    Indented and newline-terminated on purpose: this is a file somebody opens in an editor,
    unlike anything else the service writes.
    """
    return ChannelListDocument.of(channels).model_dump_json(indent=2) + "\n"


def save_channels(path: Path, channels: ChannelList) -> None:
    """Write the channel list where a person can read and repair it."""
    write_atomic(path, channels_json(channels))
