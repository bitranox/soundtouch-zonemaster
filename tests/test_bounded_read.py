"""The one reader of a document whose size somebody else decides: chunk by chunk, up to a cap."""

import io

import pytest

from soundtouch_zonemaster.adapters.bounded_read import CHUNK_BYTES, DocumentTooLargeError, read_bounded

LIMIT = 3 * CHUNK_BYTES


class _Counted(io.RawIOBase):
    """A stream of ``size`` spaces that records how much each read asked for."""

    def __init__(self, size: int) -> None:
        super().__init__()
        self.left = size
        self.asked: list[int] = []

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1, /) -> bytes:
        self.asked.append(size)
        served = self.left if size < 0 else min(size, self.left)
        self.left -= served
        return b" " * served


@pytest.mark.parametrize("size", [0, 1, CHUNK_BYTES, LIMIT - 1, LIMIT])
def test_a_document_up_to_the_cap_is_read_whole(size: int) -> None:
    assert read_bounded(io.BytesIO(b"x" * size), limit=LIMIT, origin="standard input") == b"x" * size


def test_one_byte_past_the_cap_is_refused_naming_the_origin_and_the_cap() -> None:
    with pytest.raises(DocumentTooLargeError, match=rf"^standard input: larger than {LIMIT} bytes$"):
        read_bounded(_Counted(LIMIT + 1), limit=LIMIT, origin="standard input")


def test_an_endless_document_is_left_after_the_cap_and_never_asked_for_more_than_a_chunk() -> None:
    """The size of a read is allocated before a byte arrives, so the cap itself may not be asked for."""
    stream = _Counted(1 << 40)
    with pytest.raises(DocumentTooLargeError):
        read_bounded(stream, limit=LIMIT, origin="standard input")
    assert (1 << 40) - stream.left <= LIMIT + CHUNK_BYTES
    assert {0 < asked <= CHUNK_BYTES for asked in stream.asked} == {True}
