"""The service's stop, as it looks when it lands in the page: an exception in whatever frame runs.

``lib_cli_exit_tools``' handlers RAISE a signal (``SigIntInterrupt``, ``SigTermInterrupt``, both
``RuntimeError``) into the frame the main thread is running when it arrives. The service command
does not let them do that while it holds the zone: ``adapters/cli/stopping`` turns the signal into
a cancel of the hold, which passes every ``except Exception``. This is the second line, for a run
started without that routing (``hold_the_zone`` awaited by a caller other than the command): an
``except Exception`` in a request handler or around the page's task would read such a raised stop
as one failed request and the house would run on with its zone never dissolved, so those ask this
first.
"""

import lib_cli_exit_tools

__all__ = ["is_a_stop"]


def is_a_stop(exc: BaseException) -> bool:
    """Whether ``exc`` is the service being stopped by a signal, rather than something that failed."""
    return isinstance(exc, lib_cli_exit_tools.CliSignalError)
