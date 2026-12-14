"""The station library's data repo on GitHub: which commit is newest, and its archive.

Two requests a day at most. ``latest`` asks GitHub's commits endpoint for the sha of the default
branch only (``Accept: application/vnd.github.sha`` answers with the bare 40 characters), so the
house compares one string with the sha it stored and downloads nothing when they agree.
``download`` streams ``codeload.github.com/<repo>/tar.gz/<sha>`` into a staging file in pieces of
:data:`CHUNK_BYTES`, refusing the moment the body passes ``cap_bytes``; on ANY failure the staging
file is removed, so a half archive is never left for the next step to read.

Each call is bounded as a whole by ``asyncio.timeout``, at the deadlines the caller hands in
(:class:`~soundtouch_zonemaster.domain.library.LibraryDeadlines`, two settings), and the client is
built with no deadline of its own
(``adapters/http_client.py`` says why: an anyio deadline swallows a stop that lands with it).
Every failure is a :class:`~soundtouch_zonemaster.application.errors.LibraryFetchError` naming
what went wrong; a stop is a cancellation and passes through untouched.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Final

import httpx

from ...__init__conf__ import version
from ...application.errors import LibraryFetchError
from ...domain.library import is_repo_name
from ..http_client import client_without_deadline

if TYPE_CHECKING:
    from pathlib import Path

    from ...domain.library import LibraryDeadlines

__all__ = [
    "CHUNK_BYTES",
    "GITHUB_API",
    "GITHUB_CODELOAD",
    "USER_AGENT",
    "GitHubLibrary",
    "open_library_fetch",
]

GITHUB_API: Final = "https://api.github.com"
GITHUB_CODELOAD: Final = "https://codeload.github.com"
USER_AGENT: Final = f"soundtouch-zonemaster-stations/{version}"
"""The User-Agent every request of the station library sends, the curator's included."""

CHUNK_BYTES: Final = 64 * 1024
"""What the download holds at once, whatever the archive's size."""

_SHA: Final = re.compile(r"[0-9a-f]{40}")
_SHA_ANSWER_BYTES: Final = 64
"""The most the commits endpoint may answer with: a sha and a newline, with room to spare."""
_OK: Final = 200


class GitHubLibrary:
    """One data repo, read over HTTPS. Holds no connection between calls."""

    def __init__(
        self,
        repo: str,
        *,
        cap_bytes: int,
        deadlines: LibraryDeadlines,
        hosts: tuple[str, str] = (GITHUB_API, GITHUB_CODELOAD),
    ) -> None:
        """``hosts`` is the (API, codeload) pair; only a test changes it."""
        if not is_repo_name(repo):
            message = f"not a GitHub repository (owner/name): {repo!r}"
            raise ValueError(message)
        self.repo = repo
        self.cap_bytes = cap_bytes
        self._api, self._codeload = (host.rstrip("/") for host in hosts)
        self.deadlines = deadlines

    async def latest(self) -> str:
        """The sha the data repo's default branch points at now."""
        url = f"{self._api}/repos/{self.repo}/commits/HEAD"
        try:
            async with (
                asyncio.timeout(self.deadlines.latest_s),
                self._client() as client,
                client.stream("GET", url, headers={"Accept": "application/vnd.github.sha"}) as answer,
            ):
                _require_ok(answer, what="the newest commit")
                body = await _read_at_most(answer, _SHA_ANSWER_BYTES)
        except TimeoutError as exc:
            raise LibraryFetchError(self._no_answer("the newest commit", self.deadlines.latest_s)) from exc
        except httpx.HTTPError as exc:
            message = f"{self.repo}: the newest commit could not be read ({type(exc).__name__})"
            raise LibraryFetchError(message) from exc
        sha = body.decode("ascii", errors="replace").strip()
        if not _SHA.fullmatch(sha):
            message = f"{self.repo}: GitHub answered something that is not a commit sha ({len(body)} bytes)"
            raise LibraryFetchError(message)
        return sha

    async def download(self, sha: str, dest: Path) -> int:
        """The archive of commit ``sha`` written to ``dest``; the bytes written. ``dest`` is gone on failure."""
        if not _SHA.fullmatch(sha):
            message = f"not a commit sha: {sha!r}"
            raise ValueError(message)
        url = f"{self._codeload}/{self.repo}/tar.gz/{sha}"
        done = False
        try:
            written = await self._stream_to(url, dest)
            done = True
            return written
        except TimeoutError as exc:
            raise LibraryFetchError(self._no_answer("the archive", self.deadlines.download_s)) from exc
        except httpx.HTTPError as exc:
            message = f"{self.repo}: the archive could not be downloaded ({type(exc).__name__})"
            raise LibraryFetchError(message) from exc
        except OSError as exc:
            message = f"{self.repo}: the archive could not be written to {dest} ({exc.strerror or type(exc).__name__})"
            raise LibraryFetchError(message) from exc
        finally:
            if not done:
                dest.unlink(missing_ok=True)

    async def _stream_to(self, url: str, dest: Path) -> int:
        written = 0
        async with (
            asyncio.timeout(self.deadlines.download_s),
            self._client() as client,
            client.stream("GET", url) as answer,
        ):
            _require_ok(answer, what="the archive")
            with dest.open("wb") as staging:
                async for chunk in answer.aiter_bytes(CHUNK_BYTES):
                    written += len(chunk)
                    if written > self.cap_bytes:
                        message = f"{self.repo}: the archive is larger than {self.cap_bytes} bytes; refused"
                        raise LibraryFetchError(message)
                    staging.write(chunk)
        return written

    def _client(self) -> httpx.AsyncClient:
        return client_without_deadline(headers={"User-Agent": USER_AGENT}, follow_redirects=True)

    def _no_answer(self, what: str, deadline_s: float) -> str:
        return f"{self.repo}: {what} did not arrive within {deadline_s:g} s"


def open_library_fetch(repo: str, *, cap_bytes: int, deadlines: LibraryDeadlines) -> GitHubLibrary:
    """The production :class:`~soundtouch_zonemaster.application.ports.OpenLibraryFetch`."""
    return GitHubLibrary(repo, cap_bytes=cap_bytes, deadlines=deadlines)


def _require_ok(answer: httpx.Response, *, what: str) -> None:
    if answer.status_code != _OK:
        message = f"{answer.request.url.host}: {what} was answered with HTTP {answer.status_code}"
        raise LibraryFetchError(message)


async def _read_at_most(answer: httpx.Response, limit: int) -> bytes:
    body = b""
    async for chunk in answer.aiter_bytes():
        body += chunk
        if len(body) > limit:
            message = f"{answer.request.url.host}: answered more than {limit} bytes where a commit sha was expected"
            raise LibraryFetchError(message)
    return body
