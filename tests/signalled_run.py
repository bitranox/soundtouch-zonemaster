"""A stand-in for a command's run that sends its own process a stop signal from an asyncio callback.

The signal is sent from a callback the event loop runs (``loop.call_soon``), because that is where
a raised stop is lost: asyncio's callback runner logs whatever a callback raises and runs on. A
command that routes the signal into a cancel of its run sees the run cancelled; one that lets
``lib_cli_exit_tools`` raise it there never does, and the run then ends by itself after
``WAIT_S`` and answers ``ExitCode.REFUSED``, so the test fails on its exit code instead of hanging.
"""

import asyncio
import os
from dataclasses import dataclass

from soundtouch_zonemaster.application.outcome import ExitCode

__all__ = ["WAIT_S", "SignalledRun"]

WAIT_S = 10.0
"""How long the run waits to be cancelled. Spent only when the stop was lost."""


@dataclass
class SignalledRun:
    """The run a command is handed: it signals ``signum`` to this process, then waits to be cancelled."""

    signum: int
    cancelled: bool = False

    async def __call__(self, _options: object) -> int:
        """Send the signal from a loop callback, and record whether it came back as a cancel."""
        asyncio.get_running_loop().call_soon(os.kill, os.getpid(), self.signum)
        try:
            await asyncio.sleep(WAIT_S)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return ExitCode.REFUSED
