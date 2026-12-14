"""The house's web page as the service sees it: what it may read, and the worker that serves it.

Tenth in the chain, above the keys and below the service that starts it.
Every answer is a read of the state the service keeps or a store call through the worker, and
every store call is bounded, so a database that hangs answers the page "busy" while the zone, its
clock and its frames go on. The worker can never stand the house down: a page that cannot listen
is said once and the house runs on without it. Only the service's own stop, when its signal lands
in the page, is carried on to the hold, which stands the house down as for a stop anywhere else.
Nor can it delay the stand-down: it is let go after it, within ``PAGE_STOP_BOUND_S``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from ...domain.browse import PAGE_ROWS, SEARCH_ROWS, NowOn, PageStatus, speaker_lines
from ..errors import PageServerError
from ..ports import PAGE_STOP_BOUND_S
from .keys import KeyReading

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from ...domain.browse import SearchHit, ShelfFilter, ShelfPage, ShelfSummary
    from ...domain.channellist import Channel
    from ...domain.favourites import Favourite, FavouriteRow
    from ...domain.library import Shelf

__all__ = ["PAGE_READ_BOUND_S", "PageAnswers", "bounded"]

PAGE_READ_BOUND_S: Final = 5.0
"""How long one page read waits for the store: a library update holds the store thread about a
second, a database host that went away far longer, and a page waiting past this is told busy."""


async def bounded[T](awaitable: Awaitable[T], *, seconds: float = PAGE_READ_BOUND_S) -> T:
    """``awaitable``'s answer, or ``TimeoutError`` once ``seconds`` have passed.

    A queued write outlives the timeout (the store worker shields it), so "busy" on a write means
    "not confirmed", not "not done".
    """
    async with asyncio.timeout(seconds):
        return await awaitable


class PageAnswers(KeyReading):
    """The ``HouseFace`` the page server is handed, and the worker that serves it."""

    async def page_status(self) -> PageStatus:
        """One bound over both reads it makes, so the status answers busy within ``PAGE_READ_BOUND_S``."""
        return await bounded(self._page_status())

    async def _page_status(self) -> PageStatus:
        library = await self.store.library_status()
        names = {device_id: speaker.name for device_id, speaker in self._speakers.items()}
        return PageStatus(
            library=library,
            house_on=self._on,
            now=await self._what_is_on(),
            speakers=speaker_lines(names, joined=self._joined.keys(), out_of_multiroom=self._out_of_multiroom),
        )

    async def shelves(self) -> tuple[ShelfSummary, ...]:
        return await bounded(self.store.library_shelves(order=self.options.shelf_order))

    async def shelf_page(self, shelf: Shelf, *, only: ShelfFilter, after: int) -> ShelfPage | None:
        call = self.store.shelf_page(shelf, only=only, after=after, limit=PAGE_ROWS, order=self.options.shelf_order)
        return await bounded(call)

    async def search(self, folded: str) -> tuple[SearchHit, ...]:
        return await bounded(self.store.search_library(folded, limit=SEARCH_ROWS, order=self.options.shelf_order))

    def house_channels(self) -> tuple[Channel, ...]:
        return self._channels.channels

    async def favourites(self) -> tuple[FavouriteRow, ...]:
        return await bounded(self.store.favourites())

    async def add_favourite(self, favourite: Favourite) -> None:
        await bounded(self.store.add_favourite(favourite, now=datetime.now(UTC)))

    async def remove_favourite(self, favourite: Favourite) -> None:
        await bounded(self.store.remove_favourite(favourite))

    async def _what_is_on(self) -> NowOn:
        """The number the house is on, its name, and for a library station the station and its shelf.

        The station on air is known by its permanent number (``heard.number``), which the library
        is asked again for its id and shelf. An update since may have retired that station, and its
        number then resolves to the shelf's #1 while the retired one plays on: an answer naming
        another station than its own is no answer, and the page is told no station rather than
        one a heart would star in its place.
        """
        number = self._channel
        if number is None:
            return NowOn(number=None, name=None, station=None, shelf=None)
        heard = self._library_channel
        if heard is None:
            channel = self._channels.by_number(number)
            return NowOn(number=number, name=None if channel is None else channel.name, station=None, shelf=None)
        pick = await self.store.resolve_library(heard.number, order=self.options.shelf_order)
        if pick is None or pick.permanent != heard.number:
            return NowOn(number=heard.number, name=heard.name, station=None, shelf=None)
        return NowOn(number=heard.number, name=heard.name, station=pick.station.id, shelf=pick.shelf)

    async def _serve_the_page(self) -> None:
        """Serve the page until the service stops; raise nothing but the service's stop (``ports.is_a_stop``)."""
        access = self.options.page_access
        if not access.page_is_on:
            self.log("page", "page: off - web.allowed_subnets names no subnet")
            return
        address = self.options.page_address
        try:
            server = self.ports.open_page_server(address=address, access=access, house=self, log=self.log)
            await server.serve()
        except PageServerError as exc:
            self.log("page", f"page: not served, the house runs on without it: {exc}")
        except Exception as exc:  # the page must never end the hold, only a stop may; named in the line
            if self.ports.is_a_stop(exc):
                raise  # the service is being stopped: _carry_a_stop_from takes it to the hold
            self.log("page", f"page: not served, the house runs on without it: {type(exc).__name__}: {exc}")

    async def _carry_a_stop_from(self, page: asyncio.Task[None]) -> None:
        """Raise, among the hold's workers, a stop that ended the page; return when the page ends any other way.

        The page is not one of the workers the hold gathers, so that it cannot delay the stand-down;
        a stop it let out would otherwise end the page's task alone, and the house would run on
        until systemd's KILL with its zone never dissolved. Raised here, it ends the hold the way a
        stop that lands in any worker does.
        """
        await asyncio.wait({page})
        if not page.cancelled() and (stop := page.exception()) is not None:
            raise stop

    async def _let_the_page_go(self, page: asyncio.Task[None] | None) -> None:
        """Wait for the page the caller already cancelled, at most ``PAGE_STOP_BOUND_S`` and a second.

        Never cancelled a second time: a second cancel would cut uvicorn's graceful stop short and
        leave its server running. ``asyncio.wait`` rather than ``await page``, because it never
        re-raises, so the page's own end cannot skip what the caller does next.
        """
        if page is None:
            return
        done, _ = await asyncio.wait({page}, timeout=PAGE_STOP_BOUND_S + 1.0)
        if not done:
            self.log("page", f"page: still stopping after {PAGE_STOP_BOUND_S + 1.0:g} s; the house is stood down")
