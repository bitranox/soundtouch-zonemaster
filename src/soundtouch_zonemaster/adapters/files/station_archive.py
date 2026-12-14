"""The downloaded station library, read straight out of its tarball: one member, one line at a time.

GitHub hands the data repo out as a gzip-compressed tar with one top directory. Nothing in it is
ever extracted: a member is read through ``tarfile``'s STREAM mode (``r|gz``), which reads the
archive front to back once and never seeks, and only a REGULAR file whose name is exactly
``<top>/stations/<cc>.jsonl`` or ``<top>/styles.json`` is opened. A symlink, a hard link, a name
holding ``..``, an absolute name, a second top directory or a file anywhere else is skipped and
reported (:class:`SkippedMember`). Not writing to disk is what removes the path-traversal class
of defect, rather than a check that guards against it.

Each line is read with a byte cap (:data:`MAX_LINE_BYTES`), decoded as UTF-8 and parsed with the
same lenient reader the line format offers the house (``StationRecord.read_lenient``). A line that
fails any of that, or that names another country than its file, is a :class:`BadLine`: the reader
goes on, and the caller decides how many bad lines it will stand.

Every read goes to the END of the archive and proves it whole before it answers: the gzip stream
is read to its trailer, whose CRC and length are checked, and the tar stream must end in its
end-of-archive blocks. ``tarfile``'s own stream mode checks neither: a download cut exactly
between two members reads as a complete archive with the later members missing (and on Python
3.15.0 a whole gzip of a tar without its end makes it spin). A library cut short reads like a
smaller one, so any of that is an :class:`ArchiveError`. So is an archive that unpacks to more
than the ``max_unpacked_bytes`` its caller gives (the download cap times ``UNPACK_RATIO``): the
compressed size is capped by the download, the unpacked one here, because both reads run on the
store's one thread.

Memory: the gzip decompression window, the tar reader's one block buffer, the last
:data:`_WINDOW_BYTES` unpacked bytes, one line of at most the cap, one record.
"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
import zlib
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING, Final

from pydantic import ValidationError

from .station_line import StationRecord, StyleFormatError, StyleTable

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = [
    "MAX_LINE_BYTES",
    "MAX_STYLES_BYTES",
    "ArchiveError",
    "BadLine",
    "SkippedMember",
    "StationLine",
    "library_lines",
    "styles_of",
]

MAX_LINE_BYTES: Final = 16 * 1024
"""The longest line read; the longest line of the first full night measured 1,714 bytes."""

MAX_STYLES_BYTES: Final = 256 * 1024
"""The largest ``styles.json`` read; 36 slots of tags and keywords are a few KiB."""


_END_OF_ARCHIVE: Final = 2 * tarfile.BLOCKSIZE
"""A tar stream ends in two zero blocks; ``tarfile`` stops at the first and checks neither."""
_WINDOW_BYTES: Final = 64 * 1024
"""How much of the unpacked stream is kept behind the read position: more than the tar reader's
read-ahead (``tarfile.RECORDSIZE``), so the end-of-archive blocks are still there to check."""
_CHUNK: Final = 64 * 1024

_STATION_FILE: Final = re.compile(r"[a-z]{2}\.jsonl")
_STATION_PATH_PARTS: Final = 2
"""``stations/<cc>.jsonl`` below the top directory: two names, nothing deeper."""
_READ_ERRORS: Final = (tarfile.TarError, EOFError, zlib.error, OSError)
"""What a broken, truncated or foreign file raises from the tar and gzip layers."""


class ArchiveError(Exception):
    """The archive cannot be read as a station library at all; the old library stays."""


class _Unpacked:
    """The archive's unpacked tar stream, counted against the cap, its last bytes kept for the end check.

    ``gzip.GzipFile`` underneath checks the trailer's CRC and length once it reads the end, and
    raises ``EOFError`` when the compressed data stops before it. Read only, front to back: the
    write, seek and close the tar reader's file protocol names are never called in stream mode.
    """

    def __init__(self, compressed: gzip.GzipFile, *, name: str, cap: int) -> None:
        self._compressed = compressed
        self._name = name
        self._cap = cap
        self.position = 0
        self._window = bytearray()
        self._window_start = 0

    def read(self, size: int = -1) -> bytes:
        data = self._compressed.read(size if size >= 0 else _CHUNK)
        self.position += len(data)
        if self.position > self._cap:
            message = f"{self._name}: unpacks to more than {self._cap} bytes"
            raise ArchiveError(message)
        self._window += data
        surplus = len(self._window) - _WINDOW_BYTES
        if surplus > 0:
            del self._window[:surplus]
            self._window_start += surplus
        return data

    def tell(self) -> int:
        return self.position

    def write(self, _data: bytes, /) -> int:
        raise io.UnsupportedOperation("write")

    def seek(self, _offset: int, /) -> int:
        raise io.UnsupportedOperation("seek")

    def close(self) -> None:
        """Nothing to close: the gzip reader underneath belongs to the caller's ``with``."""

    def prove_the_end(self, offset: int) -> None:
        """Require the end-of-archive blocks at ``offset``, then read the rest so the gzip trailer is checked."""
        end = offset + _END_OF_ARCHIVE
        while self.position < end and self.read(end - self.position):
            pass
        block = self._window[offset - self._window_start : end - self._window_start]
        if offset < self._window_start or len(block) < _END_OF_ARCHIVE or any(block):
            message = f"{self._name}: the tar stream does not end in its end-of-archive blocks (cut short?)"
            raise ArchiveError(message)
        while self.read(_CHUNK):
            pass


def _whole_archive(archive: Path, *, max_unpacked_bytes: int) -> Iterator[tuple[tarfile.TarFile, tarfile.TarInfo]]:
    """Every member of ``archive`` with the reader to open it by, the archive proven whole after the last.

    The proof runs only when the caller reads to the end; both readers here always do.
    """
    with gzip.open(archive, "rb") as compressed:
        unpacked = _Unpacked(compressed, name=archive.name, cap=max_unpacked_bytes)
        with tarfile.open(fileobj=unpacked, mode="r|") as tar:
            for member in tar:
                yield tar, member
            unpacked.prove_the_end(tar.offset)


@dataclass(frozen=True, slots=True, kw_only=True)
class BadLine:
    """A line that could not be read as a station of its file: where it is, and why."""

    member: str
    line_number: int
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class StationLine:
    """A line read as a station of its file, and where it stands: for a reader that refuses a later copy."""

    record: StationRecord
    member: str
    line_number: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SkippedMember:
    """A member that is not a library file and was not read."""

    name: str
    reason: str


def library_lines(
    archive: Path, *, max_unpacked_bytes: int, max_line_bytes: int = MAX_LINE_BYTES
) -> Iterator[StationLine | BadLine | SkippedMember]:
    """Every station line of ``archive``, in member order, each a :class:`StationLine` or a :class:`BadLine`.

    Members that are not a ``stations/<cc>.jsonl`` file come out as a :class:`SkippedMember`,
    ``styles.json`` included: that one is :func:`styles_of`'s.
    """
    try:
        top: str | None = None
        for tar, member in _whole_archive(archive, max_unpacked_bytes=max_unpacked_bytes):
            top = top or _top_of(member)
            country = _station_file(member, top)
            if country is None:
                if not member.isdir() and not _is_styles(member, top):
                    yield SkippedMember(name=member.name, reason=_why_skipped(member))
                continue
            stream = tar.extractfile(member)
            if stream is None:
                continue
            yield from _lines_of(stream, member=member.name, country=country, max_line_bytes=max_line_bytes)
    except _READ_ERRORS as exc:
        message = f"{archive.name}: not a readable gzip tarball ({type(exc).__name__})"
        raise ArchiveError(message) from exc


def styles_of(archive: Path, *, max_unpacked_bytes: int, max_bytes: int = MAX_STYLES_BYTES) -> StyleTable:
    """The style table of ``archive``; refused when it is missing, too large or not a style table.

    Read to the archive's end, so an archive that is not whole is refused here, before the store
    deletes anything. A table in a format this version does not know is :class:`StyleFormatError`,
    raised as the line format raises it, so a caller can say that and nothing else.
    """
    data: bytes | None = None
    try:
        top: str | None = None
        for tar, member in _whole_archive(archive, max_unpacked_bytes=max_unpacked_bytes):
            top = top or _top_of(member)
            if data is not None or not _is_styles(member, top):
                continue
            stream = tar.extractfile(member)
            data = b"" if stream is None else stream.read(max_bytes + 1)
    except _READ_ERRORS as exc:
        message = f"{archive.name}: not a readable gzip tarball ({type(exc).__name__})"
        raise ArchiveError(message) from exc
    if data is None:
        message = f"{archive.name}: holds no styles.json as a regular file"
        raise ArchiveError(message)
    return _style_table(data, max_bytes=max_bytes)


def _style_table(data: bytes, *, max_bytes: int) -> StyleTable:
    if len(data) > max_bytes:
        message = f"styles.json is larger than {max_bytes} bytes"
        raise ArchiveError(message)
    try:
        return StyleTable.read_lenient(data.decode("utf-8"))
    except StyleFormatError:
        raise
    except (UnicodeDecodeError, ValidationError) as exc:
        message = f"styles.json is not a style table ({type(exc).__name__})"
        raise ArchiveError(message) from exc


def _top_of(member: tarfile.TarInfo) -> str:
    """The archive's one top directory, read off its first member."""
    return member.name.split("/", 1)[0]


def _parts(member: tarfile.TarInfo, top: str | None) -> list[str] | None:
    """The member's name below ``top``, or ``None`` when it is anywhere else.

    No ``..`` check is needed: the callers compare the parts EXACTLY against the two names they
    read, so a ``..``, ``.`` or empty part can never match either.
    """
    parts = member.name.split("/")
    if top is None or parts[0] != top:
        return None
    return parts[1:]


def _station_file(member: tarfile.TarInfo, top: str | None) -> str | None:
    """The upper-case country of a ``stations/<cc>.jsonl`` regular file, or ``None`` for any other member."""
    parts = _parts(member, top)
    if not member.isreg() or parts is None or len(parts) != _STATION_PATH_PARTS or parts[0] != "stations":
        return None
    if not _STATION_FILE.fullmatch(parts[1]):
        return None
    return parts[1][:2].upper()


def _is_styles(member: tarfile.TarInfo, top: str | None) -> bool:
    return member.isreg() and _parts(member, top) == ["styles.json"]


def _why_skipped(member: tarfile.TarInfo) -> str:
    return "not a library file" if member.isreg() else "not a regular file"


def _lines_of(stream: IO[bytes], *, member: str, country: str, max_line_bytes: int) -> Iterator[StationLine | BadLine]:
    number = 0
    while raw := stream.readline(max_line_bytes + 1):
        number += 1
        if len(raw) > max_line_bytes and not raw.endswith(b"\n"):
            _skip_the_rest_of_the_line(stream, max_line_bytes)
            yield BadLine(member=member, line_number=number, reason=f"longer than {max_line_bytes} bytes")
            continue
        yield _record_or_bad(raw.rstrip(b"\r\n"), member=member, line_number=number, country=country)


def _skip_the_rest_of_the_line(stream: IO[bytes], chunk: int) -> None:
    while (rest := stream.readline(chunk)) and not rest.endswith(b"\n"):
        pass


def _record_or_bad(raw: bytes, *, member: str, line_number: int, country: str) -> StationLine | BadLine:
    try:
        record = StationRecord.read_lenient(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return BadLine(member=member, line_number=line_number, reason="not UTF-8")
    except ValidationError as exc:
        return BadLine(
            member=member, line_number=line_number, reason=f"not a station line ({exc.error_count()} problem(s))"
        )
    if record.country != country:
        return BadLine(
            member=member, line_number=line_number, reason=f"country {record.country} in the file of {country}"
        )
    return StationLine(record=record, member=member, line_number=line_number)
