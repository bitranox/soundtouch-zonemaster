"""The library update end to end: the real GitHub adapter, the worker, and the real house store.

The other library tests each stop at a seam (a fake ``LibraryFetch`` for the worker, a local
server for the adapter, an archive file for the store). This one joins them: an ``http.server``
on an ephemeral loopback port stands in for both GitHub hosts and serves a real gzip tarball, the
service's own worker asks it through ``GitHubLibrary``, and the archive lands in the house
database - SQLite always, PostgreSQL too when ``ZONEMASTER_TEST_POSTGRES_URL`` names one, like the
store tests. No fixed port is bound, so it may run beside any other test.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar

import pytest
from library_archive import Archive, Line, library_of, write_archive
from service_log import recording_into

from soundtouch_zonemaster.adapters.stations.fetch import GitHubLibrary
from soundtouch_zonemaster.application.options import ServiceOptions
from soundtouch_zonemaster.application.zone_service import ZoneService
from soundtouch_zonemaster.composition import build_production
from soundtouch_zonemaster.domain.library import ShelfOrder

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from soundtouch_zonemaster.domain.library import LibraryDeadlines

pytestmark = pytest.mark.os_agnostic

SHA = "0123456789abcdef0123456789abcdef01234567"
SHA_REFUSED = "fedcba9876543210fedcba9876543210fedcba98"
REPO = "example/stations"
LINES = (Line(n=1, country="AT", votes=60), Line(n=2, country="DE", votes=900))


@dataclass
class _DataRepo:
    """What the stand-in for GitHub serves, and every path it was asked for."""

    archive: bytes
    sha: str = SHA
    asked: list[str] = field(default_factory=list[str])


class _Handler(BaseHTTPRequestHandler):
    repo: ClassVar[_DataRepo]

    def do_GET(self) -> None:
        repo = self.repo
        repo.asked.append(self.path)
        if self.path == f"/repos/{REPO}/commits/HEAD":
            body = repo.sha.encode() + b"\n"
        elif self.path == f"/{REPO}/tar.gz/{repo.sha}":
            body = repo.archive
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the stdlib's own name
        return


@pytest.fixture
def data_repo(tmp_path: Path) -> Iterator[tuple[str, _DataRepo]]:
    archive = write_archive(tmp_path / "source.tar.gz", Archive(lines=library_of(LINES))).read_bytes()
    repo = _DataRepo(archive=archive)
    handler = type("Handler", (_Handler,), {"repo": repo})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", repo
    httpd.shutdown()
    httpd.server_close()


class _LibraryService(ZoneService):
    """The service with one door onto its library worker: one update, as it runs every day."""

    async def update_once(self) -> None:
        await self._update_the_library()


ORDER = ShelfOrder(house_countries=(), world_floor=50, country_floor=5)


async def _opened(base: str, database: str, logs: list[str]) -> _LibraryService:
    """The service on ``database``, its library asked through the production adapter at ``base``."""

    def _open_library_fetch(repo_name: str, *, cap_bytes: int, deadlines: LibraryDeadlines) -> GitHubLibrary:
        # The production adapter, pointed at the stand-in: the hosts pair is its one test seam.
        return GitHubLibrary(repo_name, cap_bytes=cap_bytes, deadlines=deadlines, hosts=(base, base))

    options = replace(
        ServiceOptions(bind_ip="192.0.2.1", device_id="AABBCC0000A1", database=database),
        library_repo=REPO,
        library_settle_s=0.0,
    )
    ports = replace(build_production().zone_ports, open_library_fetch=_open_library_fetch)
    service = _LibraryService(options, log=recording_into(logs), ports=ports)
    await service.store.open(exclusive=True)
    return service


def _library_lines(logs: list[str]) -> list[str]:
    return [line for line in logs if line.startswith("library: ")]


async def test_an_update_lands_through_the_real_adapter_and_the_same_sha_is_not_downloaded_again(
    data_repo: tuple[str, _DataRepo], house_database: str
) -> None:
    base, repo = data_repo
    logs: list[str] = []
    service = await _opened(base, house_database, logs)
    try:
        await service.update_once()
        await service.update_once()
        status = await service.store.library_status()
        pick = await service.store.resolve_library("2111", order=ORDER)
    finally:
        await service.store.close()
    assert _library_lines(logs) == [
        "library: 2 stations from 0123456, 4 new numbers, 0 bad lines",
        "library: country numbers given for good: AT=311, DE=312",
        "library: country numbers given by station count, because library.house_countries is not set",
        "library: still at 0123456, nothing to update",
    ]
    assert repo.asked == [
        f"/repos/{REPO}/commits/HEAD",
        f"/{REPO}/tar.gz/{SHA}",
        f"/repos/{REPO}/commits/HEAD",
    ], "the second update asks for the sha and downloads nothing"
    assert status is not None
    assert (status.sha, status.stations, status.bad_lines) == (SHA, 2, 0)
    assert pick is not None
    assert pick.station.id == Line(n=2).id, "the most voted station stands first on its style shelf"


async def test_an_archive_the_store_refuses_keeps_the_library_the_house_holds(
    data_repo: tuple[str, _DataRepo], house_database: str, tmp_path: Path
) -> None:
    # The data repo moves to a commit whose every line is bad: downloaded through the real adapter,
    # refused by the real store in one transaction, and the house goes on dialling yesterday's.
    base, repo = data_repo
    refused = Archive(lines={"AT": ["not a station"] * 3})
    logs: list[str] = []
    service = await _opened(base, house_database, logs)
    try:
        await service.update_once()
        repo.sha, repo.archive = SHA_REFUSED, write_archive(tmp_path / "refused.tar.gz", refused).read_bytes()
        await service.update_once()
        status = await service.store.library_status()
        pick = await service.store.resolve_library("2111", order=ORDER)
    finally:
        await service.store.close()
    refusal = _library_lines(logs)[3:]  # after the first update's three lines
    assert len(refusal) == 1, refusal
    assert refusal[0].startswith("library: not updated, keeping 0123456: ")
    assert "3 of 3 lines are not station lines" in refusal[0]
    assert repo.asked[-1] == f"/{REPO}/tar.gz/{SHA_REFUSED}", "the refused archive was downloaded"
    assert status is not None
    assert (status.sha, status.stations) == (SHA, 2), "the library the house held stays"
    assert pick is not None
    assert pick.station.id == Line(n=2).id
