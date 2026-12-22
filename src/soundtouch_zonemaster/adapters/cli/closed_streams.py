"""A stream that takes what is written and keeps none of it, for a program started without one.

Started with ``>&-`` or ``2>&-`` Python holds ``None`` where the stream would be, and every write in
the program is then an ``AttributeError``: after the work, for an envelope; before it, for the first
line a command narrates. A caller that threw the output away still asked for the work and reads the
exit code, so ``main.run`` puts one of these in the gap for as long as a command runs, and no writer
has to ask whether there is a stream.

It answers ``False`` to ``writable()``, which is how the few places that must know there is no
standard output find out (``envelope.has_stdout``).
"""

import io
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Buffer, Generator

__all__ = ["ClosedStream", "closed_streams_filled"]


class _Discarding(io.RawIOBase):
    """The byte end: every write succeeds and is dropped."""

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer, /) -> int:
        return memoryview(data).nbytes


class ClosedStream(io.TextIOWrapper):
    """A text stream standing where the process was given none.

    A real ``TextIOWrapper``, because third-party writers (click, rich) use more of one than ``write``.
    UTF-8 with ``backslashreplace`` so no text can fail to encode on its way to nowhere.
    """

    def __init__(self) -> None:
        super().__init__(io.BufferedWriter(_Discarding()), encoding="utf-8", errors="backslashreplace")

    def writable(self) -> bool:
        """``False``: nothing written here reaches anybody."""
        return False


@contextmanager
def closed_streams_filled() -> Generator[None]:
    """Have a :class:`ClosedStream` for stdout and for stderr where the process has none, and take it away after."""
    before = (sys.stdout, sys.stderr)
    if before[0] is None:
        sys.stdout = ClosedStream()
    if before[1] is None:
        sys.stderr = ClosedStream()
    try:
        yield
    finally:
        if before[0] is None:
            sys.stdout = before[0]
        if before[1] is None:
            sys.stderr = before[1]
