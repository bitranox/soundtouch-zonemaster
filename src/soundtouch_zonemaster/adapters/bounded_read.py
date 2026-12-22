"""Reading a document whose size somebody else decides, up to a cap.

Outside the adapter families because two of them read the same document: ``files`` reads a channel
list from a path and ``cli`` reads one from standard input, and neither may import the other.
"""

from typing import Final, Protocol

__all__ = ["CHUNK_BYTES", "DocumentTooLargeError", "read_bounded"]

CHUNK_BYTES: Final = 64 * 1024
"""The most one read asks for. A read allocates what it is asked for before a byte arrives, so asking
for the whole cap would cost the cap for the smallest document."""


class DocumentTooLargeError(RuntimeError):
    """The document goes on past the cap, so it is not the document the caller expects."""


class _Readable(Protocol):
    """The one thing asked of a binary stream here."""

    def read(self, size: int, /) -> bytes: ...


def read_bounded(stream: _Readable, *, limit: int, origin: str) -> bytes:
    """Every byte of ``stream``, or the refusal naming ``origin`` once it holds more than ``limit``.

    The stream is left as soon as the cap is passed, so an endless pipe ends here too. It holds the
    document up to the cap plus one chunk, whatever the stream would still send.
    """
    held = bytearray()
    while chunk := stream.read(CHUNK_BYTES):
        held += chunk
        if len(held) > limit:
            raise DocumentTooLargeError(f"{origin}: larger than {limit} bytes")
    return bytes(held)
