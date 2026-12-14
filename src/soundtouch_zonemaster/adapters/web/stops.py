"""The service's stop, as it looks when it lands in the page: an exception in whatever frame runs.

``lib_cli_exit_tools`` installs the service's SIGINT and SIGTERM handlers, and they RAISE
(``SigIntInterrupt``, ``SigTermInterrupt``, both ``RuntimeError``) into the frame the main thread
is running when the signal arrives. Most of the time that is the event loop waiting, and the stop
leaves the loop and stands the house down. When it is a page request or the page's own task, an
``except Exception`` there would read the stop as one failed request and the house would run on
until systemd's KILL, with its zone never dissolved; so the ``except`` in the request handlers and
around the page's task asks this first.

That covers a stop landing in a coroutine, not one landing in an asyncio protocol callback
(uvicorn parsing a request's bytes, the server's head-deadline timer): asyncio runs those as
callbacks and hands whatever they raise to the loop's exception handler, which logs it and runs
on, so such a stop is lost here as it is in the zone's own protocol callbacks.
"""

from __future__ import annotations

import lib_cli_exit_tools

__all__ = ["is_a_stop"]


def is_a_stop(exc: BaseException) -> bool:
    """Whether ``exc`` is the service being stopped by a signal, rather than something that failed."""
    return isinstance(exc, lib_cli_exit_tools.CliSignalError)
