"""``switch`` and ``channels``: the house database, read and changed from the command line.

``switch`` and ``channels export`` open the store WITHOUT the writer lock, so they work while the
service runs. That is the point of the switch: turning the house off is done to a running
service. ``channels import`` takes the lock and is refused while the service holds it (exit 1),
because the service keeps the list in memory and would write its own copy over the import on its
next change.

``-`` names the standard streams: ``channels export --output -`` writes the document to stdout and
``channels import -`` reads it from stdin. A path such as ``/dev/stdout`` is refused by the atomic
writer (it would rename a file over the device link), so ``-`` is the way to a pipe.
"""

import contextlib
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import rich_click as click
from pydantic import BaseModel

from ....__init__conf__ import service_command
from ....application.errors import StoreBusyError, StoreError, StoreMissingError
from ....application.options import MAX_CHANNELS_BYTES, ChannelsText
from ....application.outcome import ExitCode, OptionsError
from ...bounded_read import DocumentTooLargeError, read_bounded
from ...config.errors import ConfigInputError
from ...logging.narration import LogRouting, log
from .. import safe_console
from ..context import database_for, shared_of, store_opener_of
from ..envelope import Envelope, has_stdout, report_failure, write_envelope
from ..typed_click import argument, option

if TYPE_CHECKING:
    from collections.abc import Generator

    from ....application.ports import HouseStore
    from ..context import Shared

__all__ = [
    "STANDARD_STREAM",
    "ChannelsReport",
    "SwitchReport",
    "cli_channels",
    "cli_switch",
    "open_store_or_exit",
    "read_channels_source",
]

STANDARD_STREAM = "-"
"""The path that names stdout for an export and stdin for an import."""

STDIN_ORIGIN = "standard input"
"""What a refusal of a document read from stdin names in place of a path."""


class SwitchReport(BaseModel):
    """The switch, read back after any change this invocation made."""

    database: str
    on: bool
    changed: bool


class ChannelsReport(BaseModel):
    """What an export or an import did: how many channels, and the file involved."""

    database: str
    channels: int
    path: str


def open_store_or_exit(ctx: click.Context, shared: Shared, *, exclusive: bool, command: str) -> HouseStore:
    """The store for this invocation, opened, or the refusal reported and the context exited.

    Never created: only the service creates the house database. A verb that created one would answer
    a mistyped path with a new, empty database - ``switch off (changed)`` while the service reads
    the real one - and run as root before the first start it would leave files the service cannot
    open.
    """
    store = _configured_store_or_exit(ctx, shared, command=command)
    _open_or_exit(ctx, shared, store, exclusive=exclusive, command=command)
    return store


def _configured_store_or_exit(ctx: click.Context, shared: Shared, *, command: str) -> HouseStore:
    """The store the settings name, NOT opened yet, or the refusal of a setting that names none."""
    with _refused_or_exit(ctx, shared, command=command):
        choice = database_for(shared)
        return store_opener_of(ctx)(choice.setting, password=choice.password, log=log)


def _open_or_exit(ctx: click.Context, shared: Shared, store: HouseStore, *, exclusive: bool, command: str) -> None:
    """Open ``store``, never creating it, or report why it cannot be opened and exit."""
    with _refused_or_exit(ctx, shared, command=command):
        store.open(exclusive=exclusive, create=False)


@contextlib.contextmanager
def _refused_or_exit(ctx: click.Context, shared: Shared, *, command: str) -> Generator[None]:
    """Report what the store refuses inside the block, and exit with that refusal's own code."""
    try:
        yield
    except ConfigInputError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    except OptionsError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(exc.exit_code)
    except StoreBusyError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.REFUSED)
    except StoreMissingError as exc:
        remedy = f"{exc}; only the service creates the house database - start the service once, or check the setting"
        report_failure(StoreMissingError(remedy), command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    except StoreError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)


@click.command("switch", context_settings={"help_option_names": ["-h", "--help"]})
@argument("word", required=False, type=click.Choice(["on", "off"]))
@click.pass_context
def cli_switch(ctx: click.Context, *, word: str | None) -> None:
    """Show the switch, or set it: off stands the house down, on lets the service take it in again."""
    shared = shared_of(ctx)
    command = f"{service_command} switch"
    store = open_store_or_exit(ctx, shared, exclusive=False, command=command)
    try:
        changed = False if word is None else store.set_switch(on=word == "on")
        where = store.where
        report = SwitchReport(database=where, on=store.is_on(), changed=changed)
    finally:
        store.close()
    if shared.mode.machine:
        write_envelope(Envelope[SwitchReport](ok=True, command=command, data=report), mode=shared.mode)
        return
    safe_console.echo(f"{where}: switch {'on' if report.on else 'off'}{' (changed)' if report.changed else ''}")


@click.group("channels", context_settings={"help_option_names": ["-h", "--help"]})
def cli_channels() -> None:
    """The house's channel list: export it to a file a person can edit, and import it back."""


@cli_channels.command("export", context_settings={"help_option_names": ["-h", "--help"]})
@option(
    "--output",
    "output",
    required=True,
    help="the file to write the channel list to, or - for stdout (refused with --json and --json-bare)",
)
@click.pass_context
def cli_channels_export(ctx: click.Context, *, output: str) -> None:
    """Write the channel list as the JSON document a person reads and repairs."""
    shared = shared_of(ctx)
    command = f"{service_command} channels export"
    to_stdout = output == STANDARD_STREAM
    if to_stdout:
        _refuse_unusable_stdout(ctx, shared, command=command)
        # The document is the whole of stdout, so nothing the store narrates may land there.
        LogRouting.to_stderr = True
    store = open_store_or_exit(ctx, shared, exclusive=False, command=command)
    try:
        exported = store.export_channels(None if to_stdout else Path(output))
        where = store.where
    except StoreError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    except OSError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    finally:
        store.close()
    if to_stdout:
        _write_document(exported.text)
    _report_channels(
        shared,
        command=command,
        report=ChannelsReport(database=where, channels=exported.count, path=output),
        err=to_stdout,
    )


def _refuse_unusable_stdout(ctx: click.Context, shared: Shared, *, command: str) -> None:
    """``--output -`` where stdout cannot carry the document alone.

    With ``--json`` it would hold two documents, so neither could be parsed; started with ``>&-``
    there is none.
    """
    if shared.mode.machine:
        message = (
            "--output - writes the channel list to stdout, which --json and --json-bare keep for the envelope; "
            "name a file instead"
        )
    elif not has_stdout():
        message = "channels export --output - writes standard output, which is closed; name a file instead"
    else:
        return
    report_failure(OptionsError(message, exit_code=ExitCode.ERROR), command=command, mode=shared.mode)
    ctx.exit(ExitCode.ERROR)


def _write_document(text: str) -> None:
    """The document on stdout as UTF-8 bytes, exactly what a file export holds.

    Through the byte stream rather than the console's text encoding: a channel name the console
    cannot encode would otherwise be replaced, and the piped document would no longer be the list.
    """
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


@cli_channels.command("import", context_settings={"help_option_names": ["-h", "--help"]})
@argument("path", metavar="PATH|-")
@click.pass_context
def cli_channels_import(ctx: click.Context, *, path: str) -> None:
    """Replace the channel list with a file's. Refused while the service runs; stop it first."""
    shared = shared_of(ctx)
    command = f"{service_command} channels import"
    # The settings are checked before the read, so a wrong database setting is named even when the file
    # is wrong too. The store is OPENED after it: whoever writes the pipe (or the share the file is on)
    # decides how long the read takes, and a service starting meanwhile would be refused the writer lock.
    store = _configured_store_or_exit(ctx, shared, command=command)
    try:
        source = read_channels_source(path)
    except (OptionsError, StoreError) as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    _open_or_exit(ctx, shared, store, exclusive=True, command=command)
    try:
        count = len(store.import_channels(source).channels)
        where = store.where
    except StoreError as exc:
        report_failure(exc, command=command, mode=shared.mode)
        ctx.exit(ExitCode.ERROR)
    finally:
        store.close()
    _report_channels(
        shared, command=command, report=ChannelsReport(database=where, channels=count, path=path), announce=False
    )


def read_channels_source(path: str) -> ChannelsText:
    """The document ``path`` names, ``-`` being standard input, read to its end or to ``MAX_CHANNELS_BYTES``.

    One reading rule for a file, a FIFO and standard input. Raises :class:`StoreError` naming the
    source when it cannot be read or is too large, and :class:`OptionsError` for a closed stdin.
    """
    from_stdin = path == STANDARD_STREAM
    if from_stdin and sys.stdin is None:  # started with <&-
        message = "channels import - reads standard input, which is closed; name a file instead"
        raise OptionsError(message, exit_code=ExitCode.ERROR)
    origin = STDIN_ORIGIN if from_stdin else str(Path(path))
    try:
        with contextlib.nullcontext(sys.stdin.buffer) if from_stdin else Path(path).open("rb") as stream:
            data = read_bounded(stream, limit=MAX_CHANNELS_BYTES, origin=origin)
    except OSError as exc:
        message = f"{origin}: could not be read ({type(exc).__name__})"
        raise StoreError(message) from exc
    except DocumentTooLargeError as exc:
        raise StoreError(str(exc)) from exc
    return ChannelsText(data=data, origin=origin)


def _report_channels(
    shared: Shared, *, command: str, report: ChannelsReport, announce: bool = True, err: bool = False
) -> None:
    """Report an export or an import. ``report.database`` is already the redacted display name, so
    the envelope's own field agrees with the human line by construction; ``announce`` also puts it
    ahead of the human line - ``channels import`` passes ``False``, so its own human output is
    unchanged. ``err`` puts the human line on stderr, for an export whose stdout is the document."""
    if shared.mode.machine:
        write_envelope(Envelope[ChannelsReport](ok=True, command=command, data=report), mode=shared.mode)
        return
    named = f"{report.database}: " if announce else ""
    safe_console.echo(f"{named}{report.channels} channel(s): {report.path}", err=err)
