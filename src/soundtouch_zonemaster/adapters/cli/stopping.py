"""A run of the zone, ended by SIGINT or SIGTERM as a cancel of its task rather than as an exception.

``lib_cli_exit_tools`` installs handlers that RAISE ``SigIntInterrupt`` or ``SigTermInterrupt``
(both ``RuntimeError``) into whatever frame the main thread is running. While the event loop runs,
that frame is often one that catches every ``Exception``: an asyncio callback, a protocol's
``datagram_received`` among them, whose runner logs what it raises and runs on, or an
``except Exception`` in the service or in a library it calls. A stop raised there is read as one
failed call, the house runs on until systemd's KILL, and the zone is never dissolved.

So for as long as the loop runs, a signal is turned into what asyncio itself makes of one: a
cancel of the run's task, which no ``except Exception`` takes. The stand-down in the service's
``finally`` then runs as it does for any cancel, bounded as it always is. After the loop the stop
is raised as the CLI's own exception, so a command reports it exactly as it reported the raised
one before, and that includes a run that swallowed the cancel and returned.

A second signal while the first is still being acted on raises ``KeyboardInterrupt``, which no
``except Exception`` takes either: whoever sends it wants out now.
"""

import asyncio
import signal
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Final

from lib_cli_exit_tools import CliSignalError, SigIntInterrupt, SigTermInterrupt

if TYPE_CHECKING:
    from collections.abc import Coroutine, Generator
    from types import FrameType

__all__ = ["run_until_stopped"]

_INTERRUPTS: Final[dict[int, type[CliSignalError]]] = {
    signal.SIGINT: SigIntInterrupt,
    signal.SIGTERM: SigTermInterrupt,
}
"""The signals routed into a cancel, and the exception each one is reported as afterwards."""


class _Stop:
    """The signal handler for one run: it remembers the first signal and cancels the run's task."""

    def __init__(self) -> None:
        self.signum: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Future[Any] | None = None

    def __call__(self, signum: int, _frame: FrameType | None) -> None:
        """Cancel the run on the first signal; abort on the second."""
        if self.signum is not None:
            raise KeyboardInterrupt
        self.signum = signum
        if self._loop is not None and self._task is not None:
            # Thread-safe, because it also wakes a loop asleep in its selector: a plain
            # call_soon from here would wait for whatever woke the loop next.
            self._loop.call_soon_threadsafe(self._task.cancel)

    def arm(self, loop: asyncio.AbstractEventLoop, task: asyncio.Future[Any]) -> None:
        """Point the handler at the run's task, cancelling it at once if a signal came first."""
        self._loop, self._task = loop, task
        if self.signum is not None:
            task.cancel()

    def disarm(self) -> None:
        """Forget the task: a signal after the loop has closed has nothing left to cancel."""
        self._loop, self._task = None, None


def run_until_stopped[T](main: Coroutine[Any, Any, T]) -> T:
    """Run ``main`` on a new event loop until it returns, or until SIGINT or SIGTERM cancels it.

    Returns what ``main`` returned. Raises ``SigIntInterrupt`` or ``SigTermInterrupt`` when a signal
    ended the run, ``KeyboardInterrupt`` when a second one cut it short, and whatever ``main``
    raised otherwise.

    Off the main thread no handler can be installed, so the run is the plain ``asyncio.run``.
    """
    if threading.current_thread() is not threading.main_thread():
        return asyncio.run(main)
    stop = _Stop()
    with _routed_to(stop):
        try:
            result = asyncio.run(_supervised(main, stop))
        except asyncio.CancelledError:
            if stop.signum is None:
                raise
            raise _INTERRUPTS[stop.signum]() from None
    if stop.signum is not None:
        # The run swallowed the cancel and finished: it was still stopped, and says so.
        raise _INTERRUPTS[stop.signum]()
    return result


async def _supervised[T](main: Coroutine[Any, Any, T], stop: _Stop) -> T:
    task = asyncio.ensure_future(main)
    stop.arm(asyncio.get_running_loop(), task)
    try:
        return await task
    finally:
        stop.disarm()


@contextmanager
def _routed_to(stop: _Stop) -> Generator[None]:
    """Install ``stop`` for every routed signal, and put back what was there before on the way out."""
    previous = {signum: signal.signal(signum, stop) for signum in _INTERRUPTS}
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, _restorable(signum, handler))


def _restorable(signum: int, previous: Any) -> Any:
    """The handler to put back: ``None`` means one Python did not install, so its default."""
    if previous is not None:
        return previous
    return signal.default_int_handler if signum == signal.SIGINT else signal.SIG_DFL
