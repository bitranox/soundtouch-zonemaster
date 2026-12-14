"""Reading the downloaded library archive: one member, one line, one record at a time, never extracted.

The archive comes from the network, so every member is judged by its NAME and its TYPE before a
byte of it is read: only a regular file ``<top>/stations/<cc>.jsonl`` or ``<top>/styles.json`` is
read, and everything else is skipped and reported. Nothing is written to disk, which removes the
traversal class of defect rather than guarding against it.
"""

from __future__ import annotations

import gzip
import tarfile
from typing import TYPE_CHECKING

import pytest
from library_archive import (
    TOP,
    UNPACKED_CAP,
    Archive,
    Line,
    gzip_cut_at,
    library_of,
    member_offset,
    regular,
    styles_json,
    symlink,
    write_archive,
)

from soundtouch_zonemaster.adapters.files.station_archive import (
    MAX_LINE_BYTES,
    ArchiveError,
    BadLine,
    SkippedMember,
    StationLine,
    library_lines,
    styles_of,
)
from soundtouch_zonemaster.adapters.files.station_line import StationRecord, StyleFormatError
from soundtouch_zonemaster.domain.library import UNPACK_RATIO

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic


def _read(path: Path, **kwargs: int) -> tuple[list[StationRecord], list[BadLine], list[SkippedMember]]:
    records: list[StationRecord] = []
    bad: list[BadLine] = []
    skipped: list[SkippedMember] = []
    for item in library_lines(path, max_unpacked_bytes=UNPACKED_CAP, **kwargs):
        if isinstance(item, StationLine):
            records.append(item.record)
        elif isinstance(item, BadLine):
            bad.append(item)
        else:
            skipped.append(item)
    return records, bad, skipped


def test_every_line_of_every_country_file_is_read_in_member_order(tmp_path: Path) -> None:
    stations = [Line(n=1, country="AT"), Line(n=2, country="AT"), Line(n=3, country="DE")]
    path = write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(stations)))

    records, bad, skipped = _read(path)

    assert [record.id for record in records] == [one.id for one in stations]
    assert bad == []
    assert [one.name for one in skipped] == [f"{TOP}/README.md"]


@pytest.mark.parametrize(
    ("member", "reason"),
    [
        (symlink(f"{TOP}/stations/xx.jsonl", "/etc/passwd"), "not a regular file"),
        (regular(f"{TOP}/stations/../../escape.jsonl", b"{}\n"), "not a library file"),
        (regular("/etc/absolute.jsonl", b"{}\n"), "not a library file"),
        (regular("other-top/stations/at.jsonl", b"{}\n"), "not a library file"),
        (regular(f"{TOP}/stations/sub/at.jsonl", b"{}\n"), "not a library file"),
        (regular(f"{TOP}/stations/AT.jsonl", b"{}\n"), "not a library file"),
        (regular(f"{TOP}/stations/at.json", b"{}\n"), "not a library file"),
        (regular(f"{TOP}/stations/at.jsonl/inner", b"{}\n"), "not a library file"),
    ],
    ids=["symlink", "dot-dot", "absolute", "other-top", "nested", "upper-case", "wrong-suffix", "under-a-file-name"],
)
def test_a_member_that_is_not_a_library_file_is_skipped_unread(
    tmp_path: Path, member: tarfile.TarInfo | tuple[tarfile.TarInfo, bytes], reason: str
) -> None:
    path = write_archive(
        tmp_path / "a.tar.gz",
        Archive(lines=library_of([Line(n=1)]), extra=[member]),
    )
    before = sorted(p.name for p in tmp_path.iterdir())

    records, bad, skipped = _read(path)

    assert [record.id for record in records] == [Line(n=1).id]
    assert bad == []
    assert reason in skipped[-1].reason
    assert sorted(p.name for p in tmp_path.iterdir()) == before, "nothing was extracted"


def test_an_over_long_line_is_one_bad_line_and_the_next_line_is_still_read(tmp_path: Path) -> None:
    long_name = Line(n=2, name="x" * 200).line()
    lines = {"AT": [Line(n=1).line(), long_name, Line(n=3).line()]}
    path = write_archive(tmp_path / "a.tar.gz", Archive(lines=lines))

    records, bad, _skipped = _read(path, max_line_bytes=len(long_name) - 1)

    assert [record.id for record in records] == [Line(n=1).id, Line(n=3).id]
    assert [(one.member, one.line_number) for one in bad] == [(f"{TOP}/stations/at.jsonl", 2)]
    assert "longer than" in bad[0].reason


def test_a_line_exactly_at_the_cap_is_read(tmp_path: Path) -> None:
    line = Line(n=1).line()
    path = write_archive(tmp_path / "a.tar.gz", Archive(lines={"AT": [line]}))
    records, bad, _skipped = _read(path, max_line_bytes=len(line))
    assert (len(records), bad) == (1, [])


def test_a_last_line_without_a_newline_exactly_at_the_cap_is_read(tmp_path: Path) -> None:
    line = Line(n=1).line()
    path = write_archive(tmp_path / "a.tar.gz", Archive(extra=[regular(f"{TOP}/stations/at.jsonl", line.encode())]))
    records, bad, _skipped = _read(path, max_line_bytes=len(line))
    assert (len(records), bad) == (1, [])


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("not json", "not a station line"),
        ('{"id": "x"}', "not a station line"),
        (Line(n=9, country="DE").line(), "country DE in the file of AT"),
    ],
    ids=["not-json", "missing-fields", "wrong-country"],
)
def test_a_line_that_is_not_a_station_of_its_file_is_a_bad_line(tmp_path: Path, text: str, reason: str) -> None:
    path = write_archive(tmp_path / "a.tar.gz", Archive(lines={"AT": [Line(n=1).line(), text]}))
    records, bad, _skipped = _read(path)
    assert len(records) == 1
    assert [(one.line_number, reason in one.reason) for one in bad] == [(2, True)]


def test_a_line_that_is_not_utf8_is_a_bad_line(tmp_path: Path) -> None:
    path = write_archive(
        tmp_path / "a.tar.gz",
        Archive(extra=[regular(f"{TOP}/stations/at.jsonl", Line(n=1).line().encode() + b"\n\xff\xfe\n")]),
    )
    records, bad, _skipped = _read(path)
    assert (len(records), [one.line_number for one in bad]) == (1, [2])
    assert "UTF-8" in bad[0].reason


def test_a_line_from_a_newer_curator_with_an_extra_key_is_read(tmp_path: Path) -> None:
    line = Line(n=1).line()[:-1] + ',"listeners":12}'
    path = write_archive(tmp_path / "a.tar.gz", Archive(lines={"AT": [line]}))
    records, bad, _skipped = _read(path)
    assert (len(records), bad) == (1, [])


def test_the_style_table_is_read(tmp_path: Path) -> None:
    path = write_archive(tmp_path / "a.tar.gz", Archive())
    table = styles_of(path, max_unpacked_bytes=UNPACKED_CAP)
    assert [(slot, style.name) for slot, style in table.filled()] == [
        ("11", "Rock"),
        ("12", "Jazz"),
        ("13", "News"),
        ("21", "Classical"),
    ]


def test_a_style_table_of_another_format_is_refused_as_such(tmp_path: Path) -> None:
    path = write_archive(tmp_path / "a.tar.gz", Archive(styles=styles_json(format_=2)))
    with pytest.raises(StyleFormatError):
        styles_of(path, max_unpacked_bytes=UNPACKED_CAP)


@pytest.mark.parametrize(
    "archive",
    [
        Archive(styles=None),
        Archive(styles=None, extra=[symlink(f"{TOP}/styles.json", "/etc/passwd")]),
        Archive(styles="{not json"),
    ],
    ids=["absent", "symlink", "not-json"],
)
def test_an_archive_without_a_readable_style_table_is_refused(tmp_path: Path, archive: Archive) -> None:
    path = write_archive(tmp_path / "a.tar.gz", archive)
    with pytest.raises(ArchiveError, match=r"styles\.json"):
        styles_of(path, max_unpacked_bytes=UNPACKED_CAP)


@pytest.mark.parametrize("content", [b"", b"not a tarball at all", b"\x1f\x8b\x08\x00broken"])
def test_a_file_that_is_not_a_gzip_tarball_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "a.tar.gz"
    path.write_bytes(content)
    with pytest.raises(ArchiveError, match="not a readable"):
        list(library_lines(path, max_unpacked_bytes=UNPACKED_CAP))
    with pytest.raises(ArchiveError, match="not a readable"):
        styles_of(path, max_unpacked_bytes=UNPACKED_CAP)


def test_a_truncated_tarball_is_refused_rather_than_read_as_a_shorter_library(tmp_path: Path) -> None:
    whole = write_archive(tmp_path / "a.tar.gz", Archive(lines=library_of(Line(n=n) for n in range(1, 400))))
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])
    with pytest.raises(ArchiveError, match="not a readable"):
        list(library_lines(cut, max_unpacked_bytes=UNPACKED_CAP))


def test_the_default_cap_holds_the_longest_measured_line_with_room() -> None:
    assert MAX_LINE_BYTES >= 4 * 1714


_TWO_COUNTRIES = Archive(lines=library_of([*(Line(n=n, country="AT") for n in range(1, 40)), Line(n=99, country="DE")]))


def _read_silently(path: Path) -> list[str]:
    """What tarfile's own stream reader makes of ``path``: the member names, or an exception."""
    with tarfile.open(path, mode="r|gz") as tar:
        return [member.name for member in tar]


def test_an_archive_cut_at_a_member_boundary_is_refused_rather_than_read_as_a_shorter_library(tmp_path: Path) -> None:
    whole = write_archive(tmp_path / "whole.tar.gz", _TWO_COUNTRIES)
    tar_bytes, offset = member_offset(whole, f"{TOP}/stations/de.jsonl")
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(gzip_cut_at(tar_bytes, offset))
    # The control: tarfile alone reads this as a complete archive with one country fewer.
    assert f"{TOP}/stations/at.jsonl" in _read_silently(cut)
    assert f"{TOP}/stations/de.jsonl" not in _read_silently(cut)

    with pytest.raises(ArchiveError, match="not a readable"):
        list(library_lines(cut, max_unpacked_bytes=UNPACKED_CAP))
    with pytest.raises(ArchiveError, match="not a readable"):
        styles_of(cut, max_unpacked_bytes=UNPACKED_CAP)


def test_a_whole_gzip_of_a_tar_without_its_end_is_refused(tmp_path: Path) -> None:
    whole = write_archive(tmp_path / "whole.tar.gz", _TWO_COUNTRIES)
    tar_bytes, offset = member_offset(whole, f"{TOP}/stations/de.jsonl")
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(gzip.compress(tar_bytes[:offset]))
    # The control: tarfile over a gzip reader that checks its trailer still reads it without a word.
    # (tarfile's own "r|gz" spins on this file, measured on Python 3.15.0: it is no control.)
    with gzip.open(cut) as unpacked, tarfile.open(fileobj=unpacked, mode="r|") as tar:
        assert f"{TOP}/stations/de.jsonl" not in [member.name for member in tar]

    with pytest.raises(ArchiveError, match="end-of-archive"):
        list(library_lines(cut, max_unpacked_bytes=UNPACKED_CAP))
    with pytest.raises(ArchiveError, match="end-of-archive"):
        styles_of(cut, max_unpacked_bytes=UNPACKED_CAP)


def test_a_tar_whose_end_is_not_zero_blocks_is_refused(tmp_path: Path) -> None:
    whole = write_archive(tmp_path / "whole.tar.gz", _TWO_COUNTRIES)
    tar_bytes, offset = member_offset(whole, f"{TOP}/stations/de.jsonl")
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(gzip.compress(tar_bytes[:offset] + b"\x01" * 10240))
    with pytest.raises(ArchiveError, match="end-of-archive"):
        list(library_lines(cut, max_unpacked_bytes=UNPACKED_CAP))


def test_an_archive_whose_gzip_check_sum_does_not_match_is_refused(tmp_path: Path) -> None:
    whole = write_archive(tmp_path / "whole.tar.gz", _TWO_COUNTRIES)
    data = bytearray(whole.read_bytes())
    data[-8] ^= 0xFF  # the trailer's CRC-32: the tar inside, end blocks and all, is untouched
    damaged = tmp_path / "damaged.tar.gz"
    damaged.write_bytes(bytes(data))
    assert f"{TOP}/stations/de.jsonl" in _read_silently(damaged), "the control: tarfile alone never reads the trailer"
    with pytest.raises(ArchiveError, match="not a readable"):
        list(library_lines(damaged, max_unpacked_bytes=UNPACKED_CAP))
    with pytest.raises(ArchiveError, match="not a readable"):
        styles_of(damaged, max_unpacked_bytes=UNPACKED_CAP)


def test_an_archive_that_unpacks_past_the_cap_is_refused(tmp_path: Path) -> None:
    padding = regular(f"{TOP}/padding.bin", bytes(2 * 1024 * 1024))
    bomb = write_archive(tmp_path / "bomb.tar.gz", Archive(lines=library_of([Line(n=1)]), extra=[padding]))
    assert bomb.stat().st_size < 64 * 1024, "the control: small on the wire"
    with pytest.raises(ArchiveError, match="unpacks to more than 1048576 bytes"):
        list(library_lines(bomb, max_unpacked_bytes=1024 * 1024))
    with pytest.raises(ArchiveError, match="unpacks to more than 1048576 bytes"):
        styles_of(bomb, max_unpacked_bytes=1024 * 1024)
    assert len(list(library_lines(bomb, max_unpacked_bytes=4 * 1024 * 1024))) == 3, "under the cap it is read"


def test_the_unpacked_cap_holds_the_measured_library_with_ample_room() -> None:
    compressed, unpacked = 2_270_000, 9_800_000
    """The data repo's archive, measured when the ratio was set: on the wire, and unpacked."""
    assert 3 * unpacked / compressed <= UNPACK_RATIO, "a library three times as hard to compress still fits"
