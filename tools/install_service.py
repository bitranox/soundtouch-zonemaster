#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = ["rich-click>=1.9.9", "lib_cli_exit_tools>=2.3.4", "pydantic>=2.13.5"]
# ///
"""Put the zone service on the machine that runs it: a venv, a state directory, a switch.

This is SHIPPED to the machine that runs the service and run there, rather than driven from an
admin machine as a row of ssh commands: the quoting layers between an admin machine and a container
are where a deploy quietly does something else, and a program on the host can be read, re-run and
tested. It needs ``_click.py`` and ``service_venv.py`` beside it, because the package is not
installed on that machine - installing it is what this does. The header above is what makes that
work: ``uv run install_service.py`` resolves the three dependencies on the target, which needs uv
and a route to an index. Check both before relying on it.

The switch lives in the house database, and only the package can read that database - its config
layers say WHICH one, its store says what is in it. So once the wheel is in, this asks
``service_venv.py seed-switch``, run by the new venv's own python, to make sure a first start finds
the switch OFF. That creates the database when the configured one (or, when no layer names one,
``<state-dir>/zonemaster.sqlite``) is not there yet, which is the one exception to "only the service
creates the house database": that rule keeps a TYPED path from answering a typo with a new, empty
database, and this takes no typed path; and it runs as the same user the unit runs the service as,
so the files it creates are ones the service can open.

Usage, on the target:

    uv run install_service.py --wheel /opt/zonemaster/wheels/soundtouch_zonemaster-0.1.0-....whl

Exit 0 it is installed, 2 it could not run; there is no "nothing to do" answer, because a deploy
always reinstalls the wheel. It is idempotent, and there is one thing it will not do: it never
changes a switch somebody set. Somebody may have turned the house on hours ago, and a deploy that
silently writes `off` over that stops the music with nobody having touched a speaker. A database
that exists without a switch row reads as ON, so that counts as set too: only a database this run
creates is seeded, with OFF, or with the word of an old ``zone.switch`` beside it.

The venv runs on a uv-managed CPython 3.15 (``uv venv --python 3.15 --managed-python``), never on
the machine's own Python: the distribution's interpreter is whatever version it ships, and this
program needs 3.15. A venv that exists on any other version is replaced (``--clear``) rather than
installed into, because a wheel cannot change the interpreter a venv was built on. uv keeps the
managed interpreter in ITS Python directory for the user running this - ``uv python dir`` prints
it: ``$UV_PYTHON_INSTALL_DIR`` when set, else ``$XDG_DATA_HOME/uv/python``, else
``~/.local/share/uv/python``, so ``/root/.local/share/uv/python`` for a deploy run as root - and
the venv's ``python`` is a link into it (the minor-version directory, which ``uv python upgrade``
moves to a new patch release). So the unit must run as a user that may read that directory
(the house's unit has no ``User=`` and runs as root), and removing that interpreter with ``uv
python uninstall`` takes the service's Python with it.

The systemd unit that runs what this installs belongs to the machine's own configuration, not to
this repository: systemd configuration is a property of the machine, the program a property of
this one.
"""

import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import rich_click as click
from _click import current_context, option, run_cli
from pydantic import BaseModel, ValidationError

COMMAND = "install_service"

PREFIX = Path("/opt/zonemaster")
"""Where the service's own venv goes. Under /opt because it is software this house installed
rather than software the distribution ships, and not under /tmp, which a reboot empties."""

STATE_DIR = Path("/var/lib/zonemaster")
"""The house database, unless a config layer names another. The unit declares it as its
StateDirectory, so systemd creates and owns it; this creates it too, so a first install can put
the database there before any start."""

PYTHON = "3.15"
"""The interpreter the service's venv is built on, a uv-managed CPython of this minor version."""

HELPER = Path(__file__).with_name("service_venv.py")
"""The script the new venv's python runs to reach the house database; shipped beside this one."""

COMMAND_TIMEOUT_S = 300.0
"""The bound on one command: the longest here is a ``systemctl stop``, which waits out the unit's
own stop timeout (60 s on the house's machine) and the kill after it. A command that has not
answered by then is not going to, and a deploy stuck on it cannot be told from a hung one."""

INSTALL_TIMEOUT_S = 1800.0
"""The bound on ``uv venv`` and ``uv pip install``, which may fetch an interpreter and a whole
dependency tree over a slow uplink: generous, because killing a good install half way is worse
than waiting, but still a bound."""

EXIT_OK, EXIT_ERROR = 0, 2
"""There is no "nothing to do" here, so the house's middle code is one this command cannot return.

The wheel is reinstalled on every run - that is what a deploy IS, and ``--reinstall-package`` is
there because a rebuilt wheel keeps its version - so a run that gets as far as reporting has always
changed something: a second, completely idempotent install reports ``changed: ["wheel"]`` and
exit 0.
"""


@dataclass(frozen=True)
class Install:
    """Where this install puts things on the machine it is running on."""

    prefix: Path
    state_dir: Path
    wheel: Path

    @property
    def venv(self) -> Path:
        return self.prefix / ".venv"

    @property
    def python(self) -> Path:
        """The interpreter every install goes into. Named, because uv's default is another one."""
        return self.venv / "bin" / "python"

    @property
    def venv_argv(self) -> list[str]:
        """The command that builds the venv on a uv-managed CPython 3.15, replacing whatever is there.

        ``--clear`` because this runs only when the venv is missing or on another Python, and uv
        refuses to create a venv over an existing one or a non-empty directory without it.
        """
        return ["uv", "venv", "--python", PYTHON, "--managed-python", "--clear", str(self.venv)]

    @property
    def switch(self) -> Path:
        """The switch file from before the database: never written, only read for its word."""
        return self.state_dir / "zone.switch"

    @property
    def database(self) -> Path:
        """The database when no config layer names one; ``service_venv.py`` decides which applies."""
        return self.state_dir / "zonemaster.sqlite"

    def seed_argv(self, helper: Path = HELPER) -> list[str]:
        """The seed, run by THIS venv's python: the only interpreter that has the package."""
        return [
            str(self.python),
            str(helper),
            "--json-bare",
            "seed-switch",
            "--default",
            str(self.database),
            "--legacy-switch-file",
            str(self.switch),
        ]


@dataclass(frozen=True)
class Steps:
    """What this machine still needs. The wheel is always installed and the switch always seeded
    (the seed decides for itself, from the database); the rest is what is missing or wrong."""

    create_venv: bool
    create_state_dir: bool
    replace_venv: bool = False
    """The venv is there, but on another Python than :data:`PYTHON`: it is built again."""


@dataclass(frozen=True)
class Ran:
    """What one command did. The two streams stay apart: the seed's stdout is a JSON envelope."""

    code: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return (self.stdout + self.stderr).strip()


Runner = Callable[[list[str]], Ran]
"""The process seam: every command this runs goes through one of these."""


class CommandTimedOutError(RuntimeError):
    """A command ran past its bound and was killed. Named, so a caller can say so rather than hang."""


class Report(BaseModel):
    """What an install did, for the person or the script that ran it."""

    prefix: str
    state_dir: str
    database: str
    """The house database the switch was read in, as the seed named it (never with a password)."""
    switch: str
    """``on``, ``off``, or ``unset`` (no row, which the service reads as on)."""
    wheel: str
    changed: list[str]
    warnings: list[str] = []
    """What the install did that is not what it should look like it did; each is also said on stderr."""


def plan(install: Install) -> Steps:
    """Read the machine and say what is missing or on the wrong Python. Touches nothing."""
    present = install.python.exists()
    return Steps(
        create_venv=not present,
        create_state_dir=not install.state_dir.is_dir(),
        replace_venv=present and venv_python(install.venv) != PYTHON,
    )


_MAJOR_MINOR = re.compile(r"(?P<major_minor>[0-9]+\.[0-9]+)")
"""The leading ``major.minor``; the digits are greedy, so ``3.150`` stays ``3.150`` and is not ``3.15``."""


def venv_python(venv: Path) -> str | None:
    """The ``major.minor`` the venv was built on, from its ``pyvenv.cfg``; None when it does not say.

    uv writes ``version_info`` (``3.15``, or ``3.14.4`` for a venv built on an unnamed interpreter)
    and the stdlib's ``venv`` writes ``version``; either is read. A venv whose file is missing,
    unreadable or names neither answers None, which :func:`plan` treats like any other wrong Python.
    """
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in {"version_info", "version"}:
            version = _MAJOR_MINOR.match(value.strip())
            return None if version is None else version["major_minor"]
    return None


def timeout_for(argv: Sequence[str]) -> float:
    """The bound a command runs under: the installer's own two uv steps get the long one. Pure."""
    return INSTALL_TIMEOUT_S if argv[:1] == ["uv"] and argv[1:2] in (["pip"], ["venv"]) else COMMAND_TIMEOUT_S


def run_command(argv: list[str], *, timeout_s: float | None = None) -> Ran:
    """The real runner: a subprocess, its streams captured apart, never raising for a non-zero exit.

    Every command runs under a bound (``timeout_for``, unless ``timeout_s`` names one); past it the
    process is killed and :class:`CommandTimedOutError` names it.
    """
    bound = timeout_for(argv) if timeout_s is None else timeout_s
    try:
        finished = subprocess.run(
            argv, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace", timeout=bound
        )
    except subprocess.TimeoutExpired as exc:
        message = f"{' '.join(argv[:3])} did not finish within {bound:g} s and was killed"
        raise CommandTimedOutError(message) from exc
    return Ran(code=finished.returncode, stdout=finished.stdout, stderr=finished.stderr)


def apply(install: Install, steps: Steps, *, run: Runner = run_command, helper: Path = HELPER) -> Report:
    """Make the machine match, and say what changed.

    ``run`` is the process seam, so a test proves the arguments and the files without a uv on the
    machine it runs on.

    **The order is the design.** Everything that can refuse cheaply is done before anything is
    installed: the wheel and the helper have to exist, and the state directory has to be a
    directory this can write in - each reversible, and each a thing a typed path gets wrong. The
    wheel and its dependency tree go in after them, so a bad ``--state-dir`` cannot leave the
    machine installed, unconfigured, and with no report saying which half had happened. The switch
    comes last because it cannot come earlier: it is read through the package the wheel installs.
    A seed that fails leaves the program installed and the service NOT started - this never starts
    it - and says so by name.
    """
    for needed, what in ((install.wheel, "wheel"), (helper, "helper script (ship it beside this one)")):
        if not needed.is_file():
            message = f"{needed}: no such {what}"
            raise FileNotFoundError(message)
    changed: list[str] = []
    if steps.create_state_dir:
        install.state_dir.mkdir(parents=True, exist_ok=True)
        changed.append("state_dir")
    if steps.create_venv or steps.replace_venv:
        _must(run, install.venv_argv)
        changed.append("venv")
    _must(
        run,
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(install.python),
            "--reinstall-package",
            "soundtouch-zonemaster",
            str(install.wheel),
        ],
    )
    changed.append("wheel")
    seeded = seed(install, run=run, helper=helper)
    if seeded.written:
        changed.append("switch")
    warnings = [] if seeded.configured else [_unconfigured(seeded.database)]
    for warning in warnings:
        sys.stderr.write(f"warning: {warning}\n")
    return Report(
        prefix=str(install.prefix),
        state_dir=str(install.state_dir),
        database=seeded.database,
        switch=seeded.switch,
        wheel=str(install.wheel),
        changed=changed,
        warnings=warnings,
    )


def _unconfigured(database: str) -> str:
    """The warning for a seed of the installer's default: the service has no default to meet it at."""
    return (
        f"no config layer names database.url, so the switch was seeded in the installer's default {database}; "
        "the service refuses to start until database.url names a database, and one naming any other "
        "creates that database with no switch row, which a first start reads as ON - name this one"
    )


class Seeded(BaseModel):
    """What ``service_venv.py seed-switch`` answered: the fields of its report this reads."""

    database: str
    switch: str
    written: bool
    configured: bool
    """Whether a config layer named the database, rather than the installer's default standing in."""


class SeedEnvelope(BaseModel):
    """The seed's envelope, either shape: ``data`` on success, ``error`` and ``message`` on a refusal."""

    ok: bool
    data: Seeded | None = None
    error: str | None = None
    message: str | None = None


def seed(install: Install, *, run: Runner = run_command, helper: Path = HELPER) -> Seeded:
    """Ask the new venv to seed the switch, and read its envelope. Raises naming what went wrong."""
    ran = run(install.seed_argv(helper))
    try:
        envelope = SeedEnvelope.model_validate_json(ran.stdout)
    except ValidationError:
        message = f"the switch seed answered no envelope ({ran.code}): {ran.output}"
        raise RuntimeError(message) from None
    if ran.code != 0 or not envelope.ok or envelope.data is None:
        message = f"the switch seed refused ({ran.code}): {envelope.error}: {envelope.message}"
        raise RuntimeError(message)
    return envelope.data


def _must(run: Runner, argv: list[str]) -> None:
    """Run one command, or raise naming it. A failed step must not be reported as an install."""
    ran = run(argv)
    if ran.code != 0:
        message = f"{' '.join(argv[:3])} failed ({ran.code}): {ran.output}"
        raise RuntimeError(message)


class Envelope(BaseModel):
    """The machine-readable result."""

    ok: bool
    command: str
    data: Report
    skipped: list[str] = []


class ErrorEnvelope(BaseModel):
    ok: bool = False
    command: str
    error: str
    message: str


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@option("--json-bare", "as_json_bare", is_flag=True, help="as --json, on one line for jq")
@option("--json", "as_json", is_flag=True, help="print the JSON envelope on stdout")
@option("--state-dir", default=str(STATE_DIR), show_default=True, help="where the house database lives by default")
@option("--prefix", default=str(PREFIX), show_default=True, help="where the service's venv goes")
@option("--wheel", required=True, help="the wheel built from this repository")
def cli(*, wheel: str, prefix: str, state_dir: str, as_json: bool, as_json_bare: bool) -> None:
    """Install the zone service on THIS machine. Idempotent, and it never changes a switch somebody set."""
    indent: int | None = None if as_json_bare else 2
    ctx = current_context()
    install = Install(prefix=Path(prefix), state_dir=Path(state_dir), wheel=Path(wheel))
    try:
        report = apply(install, plan(install))
    except (OSError, RuntimeError) as exc:
        # OSError and not FileNotFoundError: every file step here raises a different one of its
        # subclasses - a path that is a file where a directory belongs, a read-only parent, a full
        # disk - and each must end in the envelope, not in a traceback with an empty stdout.
        document = ErrorEnvelope(command=COMMAND, error=type(exc).__name__, message=str(exc))
        sys.stderr.write(f"{exc}\n")
        if as_json or as_json_bare:
            sys.stdout.write(document.model_dump_json(indent=indent) + "\n")
        ctx.exit(EXIT_ERROR)
    envelope = Envelope(ok=True, command=COMMAND, data=report)
    sys.stdout.write(envelope.model_dump_json(indent=indent) + "\n")
    ctx.exit(EXIT_OK)


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(cli, argv=argv, prog_name=COMMAND)


if __name__ == "__main__":
    sys.exit(main())
