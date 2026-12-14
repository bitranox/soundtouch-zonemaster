"""Build station-library tarballs the way GitHub's codeload hands them out, for the library tests.

A codeload tarball of the data repo is gzip-compressed tar with one top directory,
``<repo>-<sha>/``, holding ``stations/<cc>.jsonl`` and ``styles.json``. The helpers here write
that shape from records built in the test, one line at a time, so a test of the reader, the store
or the worker can hand over a real file and the code under test opens it exactly as it opens the
download. ``hostile`` members (a symlink, a ``../`` name, an absolute name) are added on request.
"""

from __future__ import annotations

import gzip
import io
import json
import tarfile
import uuid
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

TOP = "stations-0123abc"

UNPACKED_CAP = 512 * 1024 * 1024
"""What the store tests let an archive unpack to: far past any test archive, so no test meets it by accident."""
STYLE_NAMES = {"11": "Rock", "12": "Jazz", "13": "News", "21": "Classical"}


@dataclass(frozen=True, slots=True, kw_only=True)
class Line:
    """One station as the curator writes it; ``line()`` gives the JSON text."""

    n: int
    country: str = "AT"
    votes: int = 100
    styles: tuple[str, ...] = ("11",)
    status: str = "active"
    name: str = ""
    url: str = ""
    """Where the station streams; empty for ``streamN.example.org``, which no test fetches."""

    @property
    def id(self) -> str:
        return str(uuid.UUID(int=self.n))

    def line(self) -> str:
        return json.dumps(
            {
                "id": self.id,
                "name": self.name or f"Station {self.n}",
                "url": self.url or f"http://stream{self.n}.example.org/live",
                "codec": "mp3",
                "bitrate": 128,
                "country": self.country,
                "styles": list(self.styles),
                "votes": self.votes,
                "homepage": "",
                "favicon": "",
                "status": self.status,
                "retired_at": "2026-12-01" if self.status == "retired" else None,
            },
            separators=(",", ":"),
        )


def styles_json(names: dict[str, str] | None = None, *, format_: int = 1) -> str:
    chosen = STYLE_NAMES if names is None else names
    slots: dict[str, object] = {f"{r}{c}": None for r in "123456" for c in "123456"}
    for slot, name in chosen.items():
        slots[slot] = {"name": name, "tags": [name.casefold()], "keywords": []}
    return json.dumps({"format": format_, "slots": slots})


@dataclass(slots=True)
class Archive:
    """What to put in one tarball. ``extra`` members are added after the regular ones."""

    lines: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    styles: str | None = field(default_factory=styles_json)
    extra: list[tarfile.TarInfo | tuple[tarfile.TarInfo, bytes]] = field(
        default_factory=list[tarfile.TarInfo | tuple[tarfile.TarInfo, bytes]]
    )
    top: str = TOP
    styles_first: bool = False
    """Write ``styles.json`` before ``stations/`` rather than after it, where git's sorted order puts it."""


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def write_archive(path: Path, archive: Archive) -> Path:
    """Write ``archive`` to ``path`` as a codeload-shaped ``.tar.gz``; directories first, as git writes them."""
    with tarfile.open(path, "w:gz") as tar:
        top = tarfile.TarInfo(f"{archive.top}/")
        top.type = tarfile.DIRTYPE
        tar.addfile(top)
        _add(tar, f"{archive.top}/README.md", b"the station library\n")
        if archive.styles is not None and archive.styles_first:
            _add(tar, f"{archive.top}/styles.json", archive.styles.encode())
        stations = tarfile.TarInfo(f"{archive.top}/stations/")
        stations.type = tarfile.DIRTYPE
        tar.addfile(stations)
        for country, lines in sorted(archive.lines.items()):
            text = "".join(f"{line}\n" for line in lines)
            _add(tar, f"{archive.top}/stations/{country.lower()}.jsonl", text.encode())
        if archive.styles is not None and not archive.styles_first:
            _add(tar, f"{archive.top}/styles.json", archive.styles.encode())
        for member in archive.extra:
            if isinstance(member, tuple):
                info, data = member
                tar.addfile(info, io.BytesIO(data))
            else:
                tar.addfile(member)
    return path


def library_of(stations: Iterable[Line]) -> dict[str, list[str]]:
    """The per-country files ``stations`` make, in the order given."""
    files: dict[str, list[str]] = {}
    for one in stations:
        files.setdefault(one.country, []).append(one.line())
    return files


def many(count: int, *, countries: tuple[str, ...] = ("AT", "DE", "FR", "US")) -> Iterator[Line]:
    """``count`` stations spread over ``countries`` and four styles, votes falling as n grows."""
    for n in range(1, count + 1):
        yield Line(
            n=n,
            country=countries[n % len(countries)],
            votes=10_000 - n % 9_000,
            styles=(("11", "12", "13", "21")[n % 4],),
        )


def symlink(name: str, target: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    return info


def regular(name: str, data: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def member_offset(archive: Path, name: str) -> tuple[bytes, int]:
    """The uncompressed tar stream of ``archive``, and where the header of member ``name`` starts in it."""
    tar_bytes = gzip.decompress(archive.read_bytes())
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
        offsets = {member.name: member.offset for member in tar.getmembers()}
    return tar_bytes, offsets[name]


def gzip_cut_at(tar_bytes: bytes, offset: int) -> bytes:
    """A gzip stream of ``tar_bytes`` cut off right after the byte at ``offset``, its trailer missing.

    The deflate stream is flushed to a byte boundary exactly there, so everything before
    ``offset`` decompresses and nothing after it: the shape a download cut between two members
    has, which a reader that does not check the gzip trailer takes for a shorter archive.
    """
    compressor = zlib.compressobj(wbits=31)
    return compressor.compress(tar_bytes[:offset]) + compressor.flush(zlib.Z_FULL_FLUSH)
