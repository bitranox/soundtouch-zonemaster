"""The real-mpd fixture drives the mpd it started and no other.

``real_mpd`` has to name a port in mpd's config before mpd binds it, and in between the port is
anybody's: another worker's mpd under pytest-xdist, another test's server, a client's outbound
socket. An mpd that loses the port exits, and the fixture's readiness probe then reaches whatever
DOES hold it. A parallel ``make test`` once failed exactly so: one worker's fixture saved its
playlist into another worker's mpd ("Playlist already exists") and added a track to that worker's
queue, whose test then never reached the end it waited for.

These tests hand the fixture a port that is already held, the way that run did, and require it to
leave the holder alone and start its own mpd on another port.
"""

import asyncio
import contextlib
import secrets
import socket
from typing import TYPE_CHECKING

import pytest
from mpdfake import HOST
from test_mpdclient import ENTRY, FIXTURE, MPD_BINARY, real_mpd

from soundtouch_zonemaster.adapters.mpd.client import MpdControl

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable
    from pathlib import Path

pytestmark = [
    pytest.mark.local_only,
    pytest.mark.skipif(MPD_BINARY is None, reason="these tests start a real mpd and there is none on PATH"),
]


def _silent(_kind: str, _text: str) -> None:
    """A log that says nothing: these tests are about which mpd answers, not about the narration."""


def _a_port() -> int:
    """A number nothing holds at this moment; the fixture copes if that changes before mpd binds it."""
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def _held_first(held: int) -> Callable[[], int]:
    """A port picker whose first pick is ``held`` and whose later picks are free numbers."""
    picks = [held]

    def pick() -> int:
        return picks.pop() if picks else _a_port()

    return pick


async def _answers_as(process: asyncio.subprocess.Process, port: int, marker: str) -> bool:
    """Whether the mpd on ``port`` is ``process``: it lists ``marker``, which only its own directory holds.

    A refused connection is "not yet". A listener that never greets would hold the connect for ever,
    so the connect races the process: an mpd that lost its port exits, and that ends the wait.
    """
    probe = MpdControl(HOST, port, log=_silent)
    connect = asyncio.ensure_future(probe.connect())
    exited = asyncio.ensure_future(process.wait())
    done, _ = await asyncio.wait({connect, exited}, return_when=asyncio.FIRST_COMPLETED)
    for task in (connect, exited):
        if task not in done:
            task.cancel()
    await asyncio.wait({connect, exited})
    if exited in done:
        pytest.fail(f"the other mpd exited (rc={process.returncode}) before it answered on {port}")
    if connect.exception() is not None:
        return False
    try:
        listed = await probe.command("listplaylists")
    finally:
        await probe.close()
    if ("playlist", marker) not in listed:
        pytest.fail(f"something else answered on {port} before the other mpd did")
    return True


@contextlib.asynccontextmanager
async def _another_mpd(directory: Path) -> AsyncGenerator[tuple[int, Path]]:
    """A second, unrelated mpd on a port of its own, the way another worker's is.

    It holds the same track the fixture's own mpd does, so a fixture that drove it would get every
    answer it expects, and no playlist named ``ENTRY``, so a playlist the fixture saved into it
    shows. Yields its port and its playlist directory.
    """
    music, playlists = directory / "music", directory / "playlists"
    music.mkdir(parents=True)
    playlists.mkdir()
    (music / "track.mp3").write_bytes(FIXTURE.read_bytes())
    marker = f"another-{secrets.token_hex(8)}"
    (playlists / f"{marker}.m3u").write_text("", encoding="utf-8")
    port = _a_port()
    config = directory / "mpd.conf"
    config.write_text(
        f'music_directory "{music}"\n'
        f'playlist_directory "{playlists}"\n'
        f'db_file "{directory / "mpd.db"}"\n'
        f'log_file "{directory / "mpd.log"}"\n'
        f'bind_to_address "{HOST}"\n'
        f'port "{port}"\n'
        'audio_output {\n    type "null"\n    name "null"\n}\n',
        encoding="utf-8",
    )
    assert MPD_BINARY is not None
    process = await asyncio.create_subprocess_exec(
        MPD_BINARY,
        "--no-daemon",
        str(config),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if await _answers_as(process, port, marker):
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail(f"the other mpd never answered on {port}")
        yield port, playlists
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()


async def test_a_port_another_mpd_holds_is_left_to_that_mpd(tmp_path: Path) -> None:
    """The failure the parallel run had: the fixture's first pick is a port another mpd holds."""
    ours = tmp_path / "ours"
    ours.mkdir()
    async with _another_mpd(tmp_path / "another") as (held, their_playlists):
        async with real_mpd(ours, ports=_held_first(held)) as (port, entry):
            assert port != held, f"real_mpd handed out {held}, which another mpd holds: its test would drive that mpd"
            client = MpdControl(HOST, port, log=_silent)
            await client.connect()
            listed = await client.command("listplaylists")
            await client.close()
            assert ("playlist", entry) in listed, f"the mpd on {port} does not hold the fixture's playlist"
        assert not (their_playlists / f"{ENTRY}.m3u").exists(), "the fixture saved its playlist into the other mpd"


async def test_a_port_held_by_a_listener_that_never_greets_is_left_to_it(tmp_path: Path) -> None:
    """A port taken by something that is no mpd at all: the fixture's mpd exits, and it starts another."""
    with socket.socket() as holder:
        holder.bind((HOST, 0))
        holder.listen()
        held = int(holder.getsockname()[1])
        async with real_mpd(tmp_path, ports=_held_first(held)) as (port, _entry):
            assert port != held, f"real_mpd handed out {held}, which a listener that is no mpd holds"


async def test_a_fixture_that_never_gets_its_port_says_why(tmp_path: Path) -> None:
    """Every pick held: a bounded number of tries, then a failure that names the lost bind."""
    with socket.socket() as holder:
        holder.bind((HOST, 0))
        holder.listen()
        held = int(holder.getsockname()[1])
        with pytest.raises(AssertionError, match=f"{held}: .*Address already in use"):
            async with real_mpd(tmp_path, ports=lambda: held):
                pytest.fail(f"real_mpd handed out {held}, which a listener holds")


async def test_an_mpd_that_fails_for_another_reason_is_not_retried(tmp_path: Path) -> None:
    """Only a TAKEN port is worth another pick; any other failure is mpd's, and fails at once."""
    with socket.socket() as probe:
        try:
            probe.bind((HOST, 1))
        except PermissionError:
            pass
        else:
            pytest.skip("this user may bind port 1, so mpd's bind there would not be refused")
    picks: list[int] = []

    def port_one() -> int:
        picks.append(1)
        return 1

    with pytest.raises(AssertionError, match=r"mpd on 1 exited \(rc=\d+\): .*Permission denied"):
        async with real_mpd(tmp_path, ports=port_one):
            pytest.fail("real_mpd handed out port 1, which this user may not bind")
    assert picks == [1], "a bind refused for another reason than a taken port was tried again on new ports"


async def test_an_mpd_that_exits_during_the_test_fails_it(tmp_path: Path) -> None:
    """An mpd gone before the end may have left its port to another, so the test is not trusted."""
    with pytest.raises(AssertionError, match="no longer answered as itself at the end of the test"):
        async with real_mpd(tmp_path) as (port, _entry):
            reader, writer = await asyncio.open_connection(HOST, port)
            await reader.readline()
            writer.write(b"kill\n")
            await writer.drain()
            assert await reader.read() == b"", "mpd closes its connections as it exits"
            writer.close()
            await writer.wait_closed()
