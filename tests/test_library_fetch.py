"""Fetching the station library from GitHub, against a real HTTP server on the loopback.

The server is ``http.server`` on an ephemeral port, standing in for both GitHub hosts: it answers
the commits endpoint with a sha and the codeload path with archive bytes, or with what a test
asks for (a status, too many bytes, a body that stops coming). No fixed port is bound, so these
tests may run beside any other.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar

import pytest

from soundtouch_zonemaster.adapters.stations.fetch import CHUNK_BYTES, USER_AGENT, GitHubLibrary, open_library_fetch
from soundtouch_zonemaster.application.errors import LibraryFetchError
from soundtouch_zonemaster.domain.library import LibraryDeadlines

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic

SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "example/stations"
_DEADLINES = LibraryDeadlines(latest_s=5.0, download_s=5.0)


@dataclass
class _Script:
    """What the server answers, and what it saw."""

    status: int = 200
    sha_body: bytes = SHA.encode() + b"\n"
    archive: bytes = b"\x1f\x8b" + b"x" * 1000
    stall_after: int | None = None
    released: threading.Event = field(default_factory=threading.Event)
    seen: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])


class _Handler(BaseHTTPRequestHandler):
    script: ClassVar[_Script]

    def do_GET(self) -> None:
        script = self.script
        script.seen.append((self.path, self.headers.get("User-Agent", ""), self.headers.get("Accept", "")))
        body = script.sha_body if "/commits/" in self.path else script.archive
        self.send_response(script.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if script.stall_after is None:
            self.wfile.write(body)
            return
        self.wfile.write(body[: script.stall_after])
        self.wfile.flush()
        script.released.wait(30)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the stdlib's own name
        return


@pytest.fixture
def server() -> Iterator[tuple[str, _Script]]:
    script = _Script()
    handler = type("Handler", (_Handler,), {"script": script})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", script
    script.released.set()
    httpd.shutdown()
    httpd.server_close()


def _library(base: str, *, cap_bytes: int = 1_000_000, latest_s: float = 5.0, download_s: float = 5.0) -> GitHubLibrary:
    return GitHubLibrary(
        REPO,
        cap_bytes=cap_bytes,
        deadlines=LibraryDeadlines(latest_s=latest_s, download_s=download_s),
        hosts=(base, base),
    )


def _a_port_nobody_listens_on() -> int:
    """A port that refuses: bound once to learn a free number, then closed, so nothing holds it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def test_latest_asks_for_the_sha_alone_and_names_itself(server: tuple[str, _Script]) -> None:
    base, script = server
    assert await _library(base).latest() == SHA
    assert script.seen == [(f"/repos/{REPO}/commits/HEAD", USER_AGENT, "application/vnd.github.sha")]


@pytest.mark.parametrize("body", [b"not a sha", b"", b"A" * 40, b"0" * 41], ids=["text", "empty", "upper", "41"])
async def test_an_answer_that_is_no_sha_is_refused(server: tuple[str, _Script], body: bytes) -> None:
    base, script = server
    script.sha_body = body
    with pytest.raises(LibraryFetchError, match="not a commit sha"):
        await _library(base).latest()


async def test_an_answer_far_longer_than_a_sha_is_refused_while_it_is_read(server: tuple[str, _Script]) -> None:
    """A server that answers megabytes where 41 bytes belong is cut off after 64, never held whole."""
    base, script = server
    script.sha_body = b"0" * (8 * 1024 * 1024)
    with pytest.raises(LibraryFetchError, match="more than 64 bytes where a commit sha was expected"):
        await _library(base).latest()


async def test_the_archive_is_written_whole_and_counted(server: tuple[str, _Script], tmp_path: Path) -> None:
    base, script = server
    script.archive = bytes(range(256)) * (3 * CHUNK_BYTES // 256 + 7)
    dest = tmp_path / "staging.tar.gz"
    written = await _library(base).download(SHA, dest)
    assert (written, dest.read_bytes()) == (len(script.archive), script.archive)
    assert script.seen[0][0] == f"/{REPO}/tar.gz/{SHA}"


@pytest.mark.parametrize("status", [404, 500, 302])
async def test_a_status_other_than_200_is_refused_naming_it(
    server: tuple[str, _Script], tmp_path: Path, status: int
) -> None:
    base, script = server
    script.status = status
    dest = tmp_path / "staging.tar.gz"
    with pytest.raises(LibraryFetchError, match=f"HTTP {status}"):
        await _library(base).latest()
    with pytest.raises(LibraryFetchError, match=f"HTTP {status}"):
        await _library(base).download(SHA, dest)
    assert not dest.exists()


async def test_an_archive_over_the_cap_is_refused_and_the_staging_file_removed(
    server: tuple[str, _Script], tmp_path: Path
) -> None:
    base, script = server
    script.archive = b"x" * 10_001
    dest = tmp_path / "staging.tar.gz"
    with pytest.raises(LibraryFetchError, match="larger than 10000 bytes"):
        await _library(base, cap_bytes=10_000).download(SHA, dest)
    assert not dest.exists()


async def test_an_archive_exactly_at_the_cap_is_kept(server: tuple[str, _Script], tmp_path: Path) -> None:
    base, script = server
    script.archive = b"x" * 10_000
    assert await _library(base, cap_bytes=10_000).download(SHA, tmp_path / "staging.tar.gz") == 10_000


async def test_a_stalled_archive_ends_at_the_deadline_and_leaves_no_staging_file(
    server: tuple[str, _Script], tmp_path: Path
) -> None:
    base, script = server
    script.stall_after = 100
    dest = tmp_path / "staging.tar.gz"
    started = time.monotonic()
    with pytest.raises(LibraryFetchError, match=r"did not arrive within 0\.5 s"):
        await _library(base, latest_s=30.0, download_s=0.5).download(SHA, dest)
    elapsed = time.monotonic() - started
    assert 0.45 <= elapsed < 2.0, f"the deadline was 0.5 s and the call took {elapsed:.2f} s"
    assert not dest.exists()


async def test_a_stalled_sha_ends_at_the_deadline(server: tuple[str, _Script]) -> None:
    base, script = server
    script.stall_after = 3
    started = time.monotonic()
    with pytest.raises(LibraryFetchError, match="did not arrive"):
        await _library(base, latest_s=0.5, download_s=30.0).latest()
    assert time.monotonic() - started < 2.0


async def test_a_stop_during_the_download_passes_through_and_leaves_no_staging_file(
    server: tuple[str, _Script], tmp_path: Path
) -> None:
    base, script = server
    script.stall_after = 100
    dest = tmp_path / "staging.tar.gz"
    task = asyncio.create_task(_library(base, download_s=30.0).download(SHA, dest))
    await asyncio.sleep(0.3)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 1.0
    assert not dest.exists()


async def test_a_host_that_refuses_is_a_fetch_error(tmp_path: Path) -> None:
    refused = f"http://127.0.0.1:{_a_port_nobody_listens_on()}"
    with pytest.raises(LibraryFetchError, match="could not be read"):
        await _library(refused).latest()
    with pytest.raises(LibraryFetchError, match="could not be downloaded"):
        await _library(refused).download(SHA, tmp_path / "staging.tar.gz")


@pytest.mark.parametrize("repo", ["", "example", "a/b/c", "../x", "x/..", ".hidden/x", "a b/c"])
def test_a_repository_name_that_is_not_owner_slash_name_is_refused(repo: str) -> None:
    with pytest.raises(ValueError, match="owner/name"):
        GitHubLibrary(repo, cap_bytes=1, deadlines=_DEADLINES)


async def test_a_download_of_something_that_is_not_a_sha_is_refused_before_any_request(tmp_path: Path) -> None:
    library = GitHubLibrary(REPO, cap_bytes=1, deadlines=_DEADLINES, hosts=("http://unused", "http://unused"))
    with pytest.raises(ValueError, match="not a commit sha"):
        await library.download("../../etc", tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_the_production_opener_hands_its_cap_and_both_deadlines_to_the_library() -> None:
    """The opener the service is wired with is where the two settings enter; nothing else sets them.

    It takes no log: the library reports through what it raises, and the worker writes the line."""
    deadlines = LibraryDeadlines(latest_s=1.5, download_s=2.5)
    library = open_library_fetch(REPO, cap_bytes=7, deadlines=deadlines)
    assert (library.repo, library.cap_bytes, library.deadlines) == (REPO, 7, deadlines)
