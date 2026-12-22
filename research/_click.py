"""A typed view of the rich_click decorators, and the context accessor.

``rich_click`` re-exports click's decorators without complete type information, so under pyright
strict every ``@click.option`` reports "Type of option is partially unknown" - one error per
decorator (measured 2026-09-06: four options, four errors; ``@click.command`` is unaffected).
``get_current_context`` is typed as returning ``Context | None``, so every ``ctx.exit`` is an
optional-member access.

The house rule is to DEFINE the missing type rather than switch the rule off for the file, so this
declares the shape actually used and casts the real objects to it once. Both casts are runtime-free:
the objects returned ARE rich_click's.

This is a deliberate copy of ``tools/_click.py`` and
``src/soundtouch_zonemaster/adapters/cli/typed_click.py``. The research scripts are standalone files
that must run where the package is not installed, so they cannot import it - the same reason
``capture_model.py`` duplicates a few members of ``src/soundtouch_zonemaster/domain/enums.py``.

Beside the casts, one function: ``run_cli``, the library's runner with a handler that answers a
click USAGE error as the refusal envelope when ``--json`` or ``--json-bare`` is on argv, and that
answers output nobody could write with 2. It is the only logic here, it is identical in the three
copies, and ``tests/test_click_facades.py`` holds them to that.
"""

import errno
import json
import os
import sys
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Protocol, cast

import click
import lib_cli_exit_tools
import rich_click as _rich_click

if TYPE_CHECKING:
    from lib_cli_exit_tools.application.runner import ClickCommand
    from rich_click import Context

__all__ = ["MACHINE_FLAGS", "argument", "current_context", "option", "run_cli"]

_Decorator = Callable[[Callable[..., Any]], Callable[..., Any]]


class _OptionDecorator(Protocol):
    """``click.option`` as it is actually called here: flag names, then keyword attributes."""

    def __call__(self, *param_decls: str, **attrs: Any) -> _Decorator: ...


class _ArgumentDecorator(Protocol):
    """``click.argument`` as it is actually called here: one name, then keyword attributes."""

    def __call__(self, *param_decls: str, **attrs: Any) -> _Decorator: ...


class _ContextGetter(Protocol):
    """``click.get_current_context`` inside a running command, where a context always exists."""

    def __call__(self) -> Context: ...


# Reading the partially-typed member is the one unknown this facade exists to contain, so the
# suppression is one line wide and names its rule. Remove it when rich_click ships complete
# types for its decorator re-exports and the cast stops being needed at all.
option = cast("_OptionDecorator", _rich_click.option)  # pyright: ignore[reportUnknownMemberType]
argument = cast("_ArgumentDecorator", _rich_click.argument)  # pyright: ignore[reportUnknownMemberType]
current_context = cast("_ContextGetter", _rich_click.get_current_context)

MACHINE_FLAGS = ("--json", "--json-bare")
"""The two output flags every command here takes, in whatever position argv carries them."""

COULD_NOT_RUN = 2
"""The code every command here answers with when it could not do what was asked."""


class _Flushed:
    """A command whose output has left the process by the time it answers.

    Output smaller than the stream's buffer is written only at the exit, where the library lets a
    failure pass, so an envelope a full disk did not take used to end in exit 0.
    """

    def __init__(self, command: ClickCommand) -> None:
        self._command = command

    def main(self, *args: Any, **kwargs: Any) -> object:
        """Click's own ``main``, then a flush of standard output that may fail."""
        answered = self._command.main(*args, **kwargs)
        if sys.stdout is not None:
            sys.stdout.flush()
        return answered


def _reader_left(exc: OSError) -> bool:
    """Whether a write failed because whoever read the pipe is gone, which the library has a code for.

    The Windows C runtime reports that as an ``EINVAL`` naming no file.
    """
    bare = exc.filename is None and getattr(exc, "winerror", None) is None
    return exc.errno == errno.EPIPE or (os.name == "nt" and exc.errno == errno.EINVAL and bare)


def run_cli(command: ClickCommand, *, argv: Sequence[str] | None, prog_name: str) -> int:
    """``lib_cli_exit_tools.run_cli``, with a click USAGE error answered in the shape the caller asked for.

    A usage error - a missing option, an unknown one, a bad value - is raised while click parses,
    before any command body has read ``--json``, so every command here used to answer it with prose
    on stderr and an empty stdout. This reads the flags off argv itself and, when one is there,
    prints the same refusal envelope as every other failure; the exit code stays click's 2.

    An ``OSError`` no command answered, output on a full disk above all, ends in 2 as well: the
    library would answer with its number, 28 here and 1 for another, and 1 means "the answer is no".
    Anything else goes to the library's own handler unchanged, which keeps the signal exit codes and
    the one for a reader that closed the pipe.
    """
    given = list(sys.argv[1:] if argv is None else argv)
    machine = [flag for flag in MACHINE_FLAGS if flag in given]

    def handler(exc: BaseException) -> int:
        # Without a standard output (``>&-``) there is nowhere for an envelope, so stderr says it in prose.
        stdout = sys.stdout
        if machine and stdout is not None and stdout.writable() and isinstance(exc, click.UsageError):
            envelope = {"ok": False, "command": prog_name, "error": type(exc).__name__, "message": exc.format_message()}
            bare = "--json-bare" in machine
            text = json.dumps(
                envelope, ensure_ascii=False, indent=None if bare else 2, separators=(",", ":") if bare else None
            )
            stdout.write(text + "\n")
            return exc.exit_code
        code = lib_cli_exit_tools.handle_cli_exception(exc, signal_specs=lib_cli_exit_tools.default_signal_specs())
        return COULD_NOT_RUN if isinstance(exc, OSError) and not _reader_left(exc) else code

    return lib_cli_exit_tools.run_cli(_Flushed(command), argv=argv, prog_name=prog_name, exception_handler=handler)
