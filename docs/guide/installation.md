# Installation


The master runs on Python 3.15 and Linux, on the same LAN as the speakers. It also
needs a self-hosted SoundTouch cloud replacement to tell it who the speakers are:
[AfterTouch](https://github.com/gesellix/Bose-SoundTouch) by gesellix, set up by its own
documentation, or with the
[soundtouch-decloud](https://github.com/bitranox/soundtouch-decloud) guided setup, which an AI
assistant runs with you step by step (see [Usage](usage.md#before-the-first-start)). For MPD channels, install
[MPD](https://www.musicpd.org/) as well.

The station library is not in a release on PyPI yet. Until it is, install from the repository to
get it:

```bash
uv tool install --python 3.15 --managed-python git+https://github.com/bitranox/soundtouch-zonemaster
```

## Install with uv

[uv](https://docs.astral.sh/uv/) installs the program together with a CPython 3.15 it manages
itself, so the Python your distribution ships does not matter. Install uv by
[its own instructions](https://docs.astral.sh/uv/getting-started/installation/), then:

```bash
# the two commands, soundtouch-zonemaster and soundtouch-zonemaster-service, on the PATH
uv tool install --python 3.15 --managed-python soundtouch-zonemaster

# with PostgreSQL support
uv tool install --python 3.15 --managed-python "soundtouch-zonemaster[postgres]"

# a later release
uv tool upgrade soundtouch-zonemaster

# or run one command without installing it
uvx --python 3.15 --managed-python --from soundtouch-zonemaster soundtouch-zonemaster-service --help
```

uv keeps that Python in its own directory (`uv python dir` prints it) and links the tool's
environment to it, so `uv python uninstall 3.15` takes the program's Python with it.

## From a clone (development)

```bash
git clone https://github.com/bitranox/soundtouch-zonemaster.git
cd soundtouch-zonemaster
uv sync --locked --python 3.15 --managed-python --extra dev
make test
```

Nothing has to be installed on the speakers, and no firmware is modified. The master needs to be on
the same LAN as them.

## Supply-chain protection

This repository commits a `uv.lock`. It pins every package the project needs, transitive
dependencies included, to an exact version and to the hashes of that version's files. The
`exclude-newer` setting under `[tool.uv]` in `pyproject.toml` adds a cooldown: uv leaves any
release younger than that out of the lock. CI installs from the lock, so a hijacked release that
gets pulled again within the cooldown never reaches our builds, and a file whose hash does not
match is refused.

That protection stays in this repository. The installable package declares only lower bounds
(`>=`) for its dependencies, so a plain `uv tool install` takes the newest release of every
transitive dependency at the moment you run it. If one of them was hijacked an hour earlier, you
get the hijacked version.

To install the command line tool with a cooldown of your own (uv then skips any release younger
than 7 days, transitive ones included), or to run the exact tree our CI tests:

```bash
# the command line tool, with a cooldown of your own
uv tool install --python 3.15 --managed-python --exclude-newer "7 days" soundtouch-zonemaster

# or the exact tree our CI tests
git clone https://github.com/bitranox/soundtouch-zonemaster.git
cd soundtouch-zonemaster && uv sync --locked --python 3.15 --managed-python && uv run soundtouch-zonemaster --help
```
