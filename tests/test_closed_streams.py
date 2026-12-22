"""Both programs started without a standard output or a standard error, as ``>&-`` and ``2>&-`` start them,
and with one that takes nothing, as ``> /dev/full`` does.

Real processes, because the state under test is made by the interpreter at its start: a descriptor
that is not open leaves ``None`` where the stream would be. The exit code must be that of the work,
as it is with both streams open.
"""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
from service_database import created_by_the_service

from soundtouch_zonemaster.adapters.cli.typed_click import closed_streams_filled
from soundtouch_zonemaster.adapters.files.channel_file import channels_json
from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.domain.channellist import Channel, ChannelKind, ChannelList

LIST = ChannelList(channels=(Channel(number="1", name="One", kind=ChannelKind.RADIO, url="http://radio.example/1"),))
OUT, ERR = 1, 2
FULL = Path("/dev/full")
ROOT = Path(__file__).resolve().parents[1]
Program = Literal["service_main", "prototype_main"]


@dataclass(frozen=True, slots=True)
class _Done:
    """How a child ended, and what it said on the streams it had."""

    rc: int
    out: str
    err: str


def _start(
    program: Program, argv: list[str], *, home: Path, closed: tuple[int, ...] = (), full: tuple[int, ...] = ()
) -> _Done:
    """Run ``program`` as its console script does, the way :func:`_python` says."""
    script = f"import sys; from soundtouch_zonemaster.entry import {program}; sys.exit({program}())"
    return _python(["-c", script, *argv], home=home, closed=closed, full=full)


def _python(argv: list[str], *, home: Path, closed: tuple[int, ...] = (), full: tuple[int, ...] = ()) -> _Done:
    """Run this interpreter with the descriptors in ``closed`` not open at all.

    Those in ``full`` are the device every write to fails with ``ENOSPC``.
    """
    said = {OUT: home / "out.txt", ERR: home / "err.txt"}
    for path in said.values():
        path.write_text("", encoding="utf-8")
    opened = {fd: FULL if fd in full else path for fd, path in said.items()}
    actions = [
        (os.POSIX_SPAWN_CLOSE, fd)
        if fd in closed
        else (os.POSIX_SPAWN_OPEN, fd, str(path), os.O_WRONLY | os.O_TRUNC, 0o600)
        for fd, path in opened.items()
    ]
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home), "COLUMNS": "200"}
    pid = os.posix_spawn(sys.executable, [sys.executable, *argv], env, file_actions=actions)
    _, status = os.waitpid(pid, 0)
    return _Done(
        rc=os.waitstatus_to_exitcode(status),
        out=said[OUT].read_text(encoding="utf-8"),
        err=said[ERR].read_text(encoding="utf-8"),
    )


@pytest.fixture
def house(tmp_path: Path) -> Path:
    """A directory holding a database with the switch on, and a channel list to import into it."""
    database = created_by_the_service(tmp_path / "db.sqlite")
    store = SqlHouseStore(str(database), log=lambda _kind, _text: None)
    store.open(exclusive=False)
    store.set_switch(on=True)
    store.close()
    (tmp_path / "list.json").write_text(channels_json(LIST), encoding="utf-8")
    return tmp_path


def _held(house: Path) -> tuple[bool, ChannelList]:
    """The switch and the channel list as the database holds them now."""
    store = SqlHouseStore(str(house / "db.sqlite"), log=lambda _kind, _text: None)
    store.open(exclusive=False)
    try:
        return store.is_on(), store.load_channels()
    finally:
        store.close()


CLOSED = pytest.mark.parametrize("closed", [(OUT,), (ERR,), (OUT, ERR)], ids=["no stdout", "no stderr", "neither"])


@pytest.mark.os_posix
@CLOSED
@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "--json"])
def test_a_store_verb_does_its_work_and_answers_its_code(
    house: Path, flags: list[str], closed: tuple[int, ...]
) -> None:
    """``--json switch off`` used to switch the house off and then exit 1, "the answer is no"."""
    asked = [*flags, "--database", str(house / "db.sqlite")]
    switched = _start("service_main", [*asked, "switch", "off"], home=house, closed=closed)
    imported = _start(
        "service_main", [*asked, "channels", "import", str(house / "list.json")], home=house, closed=closed
    )
    assert (switched.rc, imported.rc) == (0, 0), switched.err + imported.err
    assert _held(house) == (False, LIST)
    assert "Traceback" not in switched.err + imported.err


@pytest.mark.os_posix
@pytest.mark.parametrize("closed", [(OUT,), (ERR,)], ids=["no stdout", "no stderr"])
@pytest.mark.parametrize(
    ("program", "argv", "code"),
    [
        ("service_main", ["--json", "config"], 0),
        ("service_main", ["config"], 0),
        ("service_main", ["--help"], 0),
        ("service_main", ["--json", "--database", "DB", "prefs"], 0),
        ("service_main", ["--json", "--database", "DB", "library", "status"], 1),
        ("service_main", ["--json", "--database", "MISSING", "switch"], 2),
        ("service_main", ["--json", "--no-such-option"], 2),
        ("service_main", ["config-deploy", "--no-such-option"], 2),
        ("prototype_main", ["--version"], 0),
        ("prototype_main", ["--json"], 2),
        ("prototype_main", ["--json", "--no-such-option"], 2),
        ("prototype_main", ["--no-such-option"], 2),
    ],
)
def test_every_command_answers_the_code_of_its_work(
    house: Path, program: Program, argv: list[str], code: int, closed: tuple[int, ...]
) -> None:
    named = {"DB": str(house / "db.sqlite"), "MISSING": str(house / "none.sqlite")}
    asked = [named.get(word, word) for word in argv]
    done = _start(program, asked, home=house, closed=closed)
    assert done.rc == code, done.err
    assert "Traceback" not in done.err


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--json", "--no-such-option"], "--no-such-option"),
        (["--json", "--database", "/none.sqlite", "switch"], "/none.sqlite"),
    ],
    ids=["a usage error", "a refusal"],
)
def test_a_refusal_with_no_stdout_for_its_envelope_is_said_on_stderr(house: Path, argv: list[str], said: str) -> None:
    done = _start("service_main", argv, home=house, closed=(OUT,))
    assert (done.rc, said in done.err) == (2, True), done.err


@pytest.mark.os_posix
@CLOSED
@pytest.mark.parametrize(
    ("argv", "code"),
    [
        pytest.param(["tools/service_venv.py", "--json", "distributions"], 0, id="service_venv"),
        pytest.param(["tools/deploy_service.py", "--json", "--dry-run", "--wheel", "MISSING"], 2, id="deploy_service"),
        pytest.param(["tools/install_service.py", "--json", "--wheel", "MISSING"], 2, id="install_service"),
        pytest.param(["research/sync_report.py", "--json", "--log", "MISSING"], 2, id="sync_report"),
    ],
)
def test_a_tool_answers_the_code_of_its_work(house: Path, argv: list[str], code: int, closed: tuple[int, ...]) -> None:
    """The tools of the repository share the runner; ``distributions`` used to do its work and exit 1."""
    asked = [str(ROOT / argv[0]), *(str(house / "none") if word == "MISSING" else word for word in argv[1:])]
    done = _python(asked, home=house, closed=closed)
    assert done.rc == code, done.err
    assert "Traceback" not in done.err


@pytest.mark.os_posix
def test_an_export_to_a_closed_stdout_is_still_refused(house: Path) -> None:
    """The one output that IS the work: with nowhere to write the list, exit 0 would be a lost backup."""
    asked = ["--database", str(house / "db.sqlite"), "channels", "export", "--output", "-"]
    done = _start("service_main", asked, home=house, closed=(OUT,))
    assert done.rc == 2
    assert done.err == "channels export --output - writes standard output, which is closed; name a file instead\n"


@pytest.mark.os_posix
def test_with_stderr_closed_stdout_holds_the_envelope_and_nothing_else(house: Path) -> None:
    """The narration has no stderr to go to; it must not come out beside the envelope instead."""
    asked = ["--json", "--database", str(house / "db.sqlite"), "channels", "import", str(house / "list.json")]
    done = _start("service_main", asked, home=house, closed=(ERR,))
    assert (done.rc, json.loads(done.out)["ok"]) == (0, True)


NEEDS_FULL = pytest.mark.skipif(not FULL.exists(), reason="the device every write to fails is Linux's /dev/full")


@NEEDS_FULL
@pytest.mark.parametrize(
    ("program", "argv"),
    [
        ("service_main", ["--json", "--database", "DB", "switch"]),
        ("service_main", ["--json-bare", "--database", "DB", "library", "status"]),
        ("service_main", ["--json", "config"]),
        ("service_main", ["config"]),
        ("service_main", ["--help"]),
        ("service_main", ["--database", "DB", "switch"]),
        ("service_main", ["--database", "DB", "library", "shelves"]),
        ("service_main", ["--database", "DB", "channels", "export", "--output", "-"]),
        ("service_main", ["--json", "--no-such-option"]),
        ("prototype_main", ["--version"]),
        ("prototype_main", ["--json", "--version"]),
    ],
)
def test_an_answer_nobody_could_write_is_no_success(house: Path, program: Program, argv: list[str]) -> None:
    """An envelope was lost with exit 0, and prose ended in 28, which is no code these programs have."""
    asked = [str(house / "db.sqlite") if word == "DB" else word for word in argv]
    done = _start(program, asked, home=house, full=(OUT,))
    assert done.rc == 2, done.err
    assert ("No space left on device" in done.err) == ("--no-such-option" not in argv), done.err


@NEEDS_FULL
@pytest.mark.parametrize(
    "argv",
    [
        ["--json", "--database", "MISSING", "switch"],
        ["--json", "--database", "MISSING", "library", "status"],
        ["--help"],
        ["--no-such-option"],
        ["--json", "--no-such-option"],
    ],
    ids=" ".join,
)
def test_with_nowhere_to_say_why_the_code_is_still_could_not_run(house: Path, argv: list[str]) -> None:
    """``> /dev/full 2>&1``: saying what failed failed as well, and the program ended in 1, "the answer is no"."""
    asked = [str(house / "none.sqlite") if word == "MISSING" else word for word in argv]
    assert _start("service_main", asked, home=house, full=(OUT, ERR)).rc == 2


@NEEDS_FULL
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["tools/service_venv.py", "--json", "distributions"], id="tools"),
        pytest.param(["tools/service_venv.py", "--help"], id="tools --help"),
        pytest.param(["research/sync_report.py", "--json", "--log", "none"], id="research"),
        pytest.param(["research/sync_report.py", "--help"], id="research --help"),
    ],
)
def test_with_nowhere_to_say_why_a_tool_answers_could_not_run(house: Path, argv: list[str]) -> None:
    assert _python([str(ROOT / argv[0]), *argv[1:]], home=house, full=(OUT, ERR)).rc == 2


@pytest.mark.os_posix
@pytest.mark.parametrize("argv", [["--json", "config"], ["--version"], ["--help"]], ids=" ".join)
def test_a_reader_that_left_has_a_code_of_its_own(house: Path, argv: list[str]) -> None:
    """``... | head -1`` is no failure of the command, and 2 would say it could not run."""
    gone, stdout = os.pipe()
    os.close(gone)
    script = "import sys; from soundtouch_zonemaster.entry import service_main; sys.exit(service_main())"
    env = {**os.environ, "HOME": str(house), "XDG_CONFIG_HOME": str(house)}
    try:
        onto_the_pipe = [(os.POSIX_SPAWN_DUP2, stdout, OUT)]
        pid = os.posix_spawn(sys.executable, [sys.executable, "-c", script, *argv], env, file_actions=onto_the_pipe)
        _, status = os.waitpid(pid, 0)
    finally:
        os.close(stdout)
    assert os.waitstatus_to_exitcode(status) == 141


def test_a_filled_stream_is_taken_away_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process gets back what it was started with, and a stream it had is never replaced."""
    monkeypatch.setattr("sys.stdout", None)
    had = sys.stderr
    with closed_streams_filled():
        assert sys.stdout.write("into nothing\n") == len("into nothing\n")
        assert sys.stderr is had
    assert sys.stdout is None
