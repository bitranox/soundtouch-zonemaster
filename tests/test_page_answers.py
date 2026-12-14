"""The page's reads are bounded, so a store that hangs answers the page busy and the house goes on."""

from __future__ import annotations

import asyncio

import pytest

from soundtouch_zonemaster.application.zone_service.page import bounded


async def test_a_read_inside_its_bound_answers() -> None:
    async def quick() -> int:
        return 7

    assert await bounded(quick(), seconds=1.0) == 7


async def test_a_read_past_its_bound_is_answered_busy_within_the_bound() -> None:
    gate = asyncio.Event()
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(TimeoutError):
        await bounded(gate.wait(), seconds=0.05)
    assert 0.05 <= loop.time() - started < 1.0
