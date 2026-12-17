"""The command line's own behaviour: what it refuses before it ever touches a speaker.

Everything here runs the real ``main`` with a real argv and no network: the checks under test all
sit ahead of the first socket. The Room5 refusal is the one that matters most - that address
is a Lifestyle console whose input flips when it is sent a POWER, so a run that reaches it is
audible in the house and hard to undo.
"""

import re
import signal
from typing import TYPE_CHECKING

import pytest
from signalled_run import SignalledRun

from soundtouch_zonemaster.__init__conf__ import shell_command, version
from soundtouch_zonemaster.adapters.logging.narration import log
from soundtouch_zonemaster.application.options import DEFAULT_BASE_URL, default_device_id
from soundtouch_zonemaster.entry import prototype_main as main

if TYPE_CHECKING:
    from soundtouch_zonemaster.application.options import Options

ROOM5 = "203.0.113.30"
BASE_ARGV = [
    "soundtouch-zonemaster",
    "--bind-ip",
    "203.0.113.190",
    "--preset-from",
    "203.0.113.21",
]


def _argv(*extra: str) -> list[str]:
    """Build an otherwise-valid argv with ``extra`` appended."""
    return [*BASE_ARGV, *extra]


def test_the_default_device_id_is_twelve_hex_digits() -> None:
    assert re.fullmatch(r"[0-9A-F]{12}", default_device_id())


def test_version_answers_with_no_other_option_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--version`` is eager: it must print and exit before any required option is missed."""
    monkeypatch.setattr("sys.argv", ["soundtouch-zonemaster", "--version"])
    assert main() == 0
    assert capsys.readouterr().out == f"{shell_command} {version}\n"


def test_a_log_line_carries_its_kind_and_text(capsys: pytest.CaptureFixture[str]) -> None:
    log("master", "listening")
    out = capsys.readouterr().out
    assert "master" in out
    assert "listening" in out


def test_a_device_id_that_is_not_twelve_hex_digits_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21", "--device-id", "nothex"))
    assert main() == 2
    assert "12 hex digits" in capsys.readouterr().err


@pytest.mark.usefixtures("a_house_that_protects_its_console")
def test_room5_is_refused_as_a_slave(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.argv", _argv("--slave", ROOM5))
    assert main() == 1
    assert "Room5" in capsys.readouterr().err


@pytest.mark.usefixtures("a_house_that_protects_its_console")
def test_room5_is_refused_as_a_late_slave(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The late-joining list is checked too; only checking --slave would leave the console reachable."""
    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21", "--late-slave", ROOM5))
    assert main() == 1
    assert "Room5" in capsys.readouterr().err


def test_ignore_selects_defaults_off_and_can_be_turned_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read where the run reads it, so the whole way from argv into Options is what is asserted.

    ``run_zone`` is a parameter of ``main``, so the substitution here is an argument rather than a
    patched global, and no socket is opened. A test of ``parse_options`` alone would have left the
    click option and the callback's signature - the two halves that actually drift - uncovered.
    """
    seen: list[Options] = []

    async def capture(options: Options) -> int:
        seen.append(options)
        return 0

    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21"))
    assert main(run_zone=capture) == 0
    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21", "--ignore-selects"))
    assert main(run_zone=capture) == 0
    assert [options.ignore_selects for options in seen] == [False, True]


def test_a_ctrl_c_ends_a_run_cleanly_rather_than_as_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl-C is how every measurement run in the flat was ended, and it exited 2 the whole time.

    The signal handler lib_cli_exit_tools installs raises SigIntInterrupt, a RuntimeError, so the
    `except KeyboardInterrupt` below it never fired and the generic handler reported "could not
    run" for a run that had just dissolved its zone correctly.
    """
    import lib_cli_exit_tools

    async def interrupted(_options: Options) -> int:
        raise lib_cli_exit_tools.SigIntInterrupt("Aborted (SIGINT).")

    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21"))

    assert main(run_zone=interrupted) == 0


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
def test_a_stop_signal_cancels_the_run_wherever_it_lands(signum: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real signal, arriving while an asyncio callback runs, cancels the run, and exits 0.

    Raised there as an exception it was logged by asyncio's callback runner and lost, and the run
    went on holding real speakers in a zone. As a cancel it reaches the run's ``finally``.
    """
    run = SignalledRun(signum)
    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21"))

    assert main(run_zone=run) == 0
    assert run.cancelled, "the signal never reached the run as a cancel"


@pytest.mark.usefixtures("isolated_config_layers")
def test_the_prototype_reads_the_service_s_registry_url_from_the_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """``[registry] url`` reaches the prototype's option record, as it reaches the service's.

    It names the service whose BMX registry completes a relative Orion preset, so a prototype that
    ignored it would complete one against a service the house does not run. The shipped default
    when nobody sets it, and the configured value when somebody does.
    """
    seen: list[Options] = []

    async def capture(options: Options) -> int:
        seen.append(options)
        return 0

    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21"))
    assert main(run_zone=capture) == 0
    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21", "--set", "registry.url=http://127.0.0.1:8123"))
    assert main(run_zone=capture) == 0
    assert [options.registry_url for options in seen] == [DEFAULT_BASE_URL, "http://127.0.0.1:8123"]


@pytest.mark.usefixtures("isolated_config_layers")
def test_a_registry_url_that_is_not_text_is_refused_by_its_own_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A bad ``[registry] url`` is named as that, not reported as a bad ``never_touch`` list."""

    async def must_not_run(_options: Options) -> int:
        raise AssertionError("the prototype must not start on a configuration it could not read")

    monkeypatch.setattr("sys.argv", _argv("--slave", "203.0.113.21", "--set", "registry.url=[1]"))
    assert main(run_zone=must_not_run) == 2
    err = capsys.readouterr().err
    assert "[registry] url" in err
    assert "never_touch" not in err
