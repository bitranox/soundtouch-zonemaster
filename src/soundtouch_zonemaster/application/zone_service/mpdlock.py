"""Who may talk to MPD: one exchange at a time, and a wait for it that knows how long it is held."""

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

__all__ = ["MPD_LOCK_WAIT_S", "MpdLock"]

MPD_LOCK_WAIT_S: Final = 2.0
"""How long somebody holding the pass's lock waits for an MPD that is in use, counted from when it
was taken into use.

Everything the house does waits behind that lock, the switch-off and a box joining included, and an
MPD that answers nothing keeps its lock for several bounded exchanges in a row. An answering MPD
loads a channel in well under this, so a key pressed while a channel loads still finds it loaded."""


class MpdLock:
    """The lock every exchange with MPD is made under, taken outright or only if it is free soon."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._changed_hands_at = 0.0
        """When it was last taken or let go, on the event loop's clock."""

    @asynccontextmanager
    async def taken(self) -> AsyncGenerator[None]:
        """Hold MPD, however long the wait for it is: for a caller that holds nothing else up."""
        async with self._lock:
            self._changed_hands()
            try:
                yield
            finally:
                self._changed_hands()

    @asynccontextmanager
    async def taken_within(self, seconds: float) -> AsyncGenerator[bool]:
        """Hold MPD if it is had within ``seconds`` from now; whether it is held."""
        async with self._taken_by(asyncio.get_running_loop().time() + seconds) as held:
            yield held

    @asynccontextmanager
    async def taken_soon(self) -> AsyncGenerator[bool]:
        """Hold MPD unless its holder has had it for ``MPD_LOCK_WAIT_S``; whether it is held.

        Counted from when the holder took it rather than from now, so several callers that come
        one after another behind a hung MPD share one wait instead of adding theirs up.
        """
        async with self._taken_by(self._changed_hands_at + MPD_LOCK_WAIT_S) as held:
            yield held

    @asynccontextmanager
    async def _taken_by(self, deadline: float) -> AsyncGenerator[bool]:
        """Hold MPD if it is free by ``deadline``. A free one is taken at once, whatever the deadline."""
        try:
            async with asyncio.timeout_at(deadline):
                await self._lock.acquire()
        except TimeoutError:
            yield False
            return
        self._changed_hands()
        try:
            yield True
        finally:
            self._changed_hands()
            self._lock.release()

    def _changed_hands(self) -> None:
        self._changed_hands_at = asyncio.get_running_loop().time()
