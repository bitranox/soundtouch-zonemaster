"""``run_until_stopped``: a stop signal is a cancel of the run, and the handlers are put back afterwards.

Each test sends a real signal to its own process. ``lib_cli_exit_tools``' raising handlers are
installed around it first, as ``run_cli`` installs them before any command runs, so a routing that
went missing loses the stop rather than killing the test process.
"""

import asyncio
import os
import signal
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from lib_cli_exit_tools import SigIntInterrupt, install_signal_handlers

from soundtouch_zonemaster.adapters.cli.stopping import run_until_stopped

if TYPE_CHECKING:
    from collections.abc import Generator

_WAIT_S = 10.0
"""How long a run waits for a cancel. Spent only when the cancel never came."""


@contextmanager
def _cli_handlers() -> Generator[None]:
    restore = install_signal_handlers()
    try:
        yield
    finally:
        restore()


def _routed() -> tuple[object, object]:
    return signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)


def test_a_run_that_ends_by_itself_returns_its_answer_and_leaves_the_handlers_as_they_were() -> None:
    async def answer() -> int:
        return 7

    with _cli_handlers():
        before = _routed()
        assert run_until_stopped(answer()) == 7
        assert _routed() == before


def test_a_run_that_swallows_the_cancel_is_still_reported_as_stopped() -> None:
    """A cancel can be swallowed on its way down; the run returned, but somebody did stop it."""

    async def swallowing() -> int:
        asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGINT)
        try:
            await asyncio.sleep(_WAIT_S)
        except asyncio.CancelledError:
            return 5
        return 0

    with _cli_handlers():
        before = _routed()
        with pytest.raises(SigIntInterrupt):
            run_until_stopped(swallowing())
        assert _routed() == before


def test_a_second_signal_during_the_clean_up_aborts_it() -> None:
    """Whoever sends a second stop wants out now, and no ``except Exception`` may hold them."""
    reached: list[str] = []

    async def slow_to_clean_up() -> int:
        asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGINT)
        try:
            await asyncio.sleep(_WAIT_S)
        except asyncio.CancelledError:
            reached.append("cancelled")
            try:
                os.kill(os.getpid(), signal.SIGINT)
                await asyncio.sleep(_WAIT_S)
            except RuntimeError:  # what a raised stop is: it must not catch the second one
                reached.append("swallowed")
            raise
        return 0

    with _cli_handlers():
        before = _routed()
        with pytest.raises(KeyboardInterrupt):
            run_until_stopped(slow_to_clean_up())
        assert _routed() == before
    assert reached == ["cancelled"]
