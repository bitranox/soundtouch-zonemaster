"""A radio-browser mirror on the loopback: ``/json/stations/search`` over a list of station rows.

It answers the one query the curator sends (vote order, ``limit``, ``offset``), records each
request's offset and User-Agent, and can be told to fail its next N requests, or every request for
one offset, with a status (and a ``Retry-After``), so mirror fallback is exercised over real HTTP.
Rows are dicts in radio-browser's own field names; ``row()`` builds one with the fields the curator
reads and a few it must ignore.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

if TYPE_CHECKING:
    from collections.abc import Generator


def row(n: int, **changes: object) -> dict[str, object]:
    """A station row as radio-browser sends it; ``n`` makes the id and, by default, the votes."""
    station: dict[str, object] = {
        "changeuuid": "ffffffff-0000-4000-8000-000000000000",
        "stationuuid": f"00000000-0000-4000-8000-{n:012x}",
        "name": f"Station {n}",
        "url": f"http://stream.example.org/{n}",
        "url_resolved": f"http://stream.example.org/{n}",
        "homepage": f"https://example.org/{n}",
        "favicon": "",
        "tags": "jazz",
        "countrycode": "AT",
        "votes": 1000 - n,
        "codec": "MP3",
        "bitrate": 128,
        "hls": 0,
        "lastcheckok": 1,
        "geo_lat": None,
    }
    station.update(changes)
    return station


@dataclass
class Mirror:
    """What the test controls and reads on one mirror."""

    base: str = ""
    rows: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    fail_next: int = 0
    fail_status: int = 502
    retry_after: str | None = None
    """When set, a failing answer carries it as its ``Retry-After`` header."""
    fail_offset: int | None = None
    """When set, every request for this offset fails with ``fail_status``: a mirror that breaks mid-pass."""
    body: bytes | None = None
    """When set, every answer is exactly these bytes with status 200."""
    ordered: bool = True
    """Sort the rows by votes, as radio-browser does; off, they are paged in the order given, so a
    test can place a row whose votes cannot be read."""
    offsets: list[int] = field(default_factory=list[int])
    agents: list[str] = field(default_factory=list[str])
    lock: threading.Lock = field(default_factory=threading.Lock)


def _handler(mirror: Mirror) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class names it
            """Quiet."""

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            with mirror.lock:
                mirror.offsets.append(int(query.get("offset", "0")))
                mirror.agents.append(self.headers.get("User-Agent", ""))
                counted = mirror.fail_next > 0
                mirror.fail_next -= int(counted)
                failing = counted or int(query.get("offset", "0")) == mirror.fail_offset
            if failing:
                extra = {} if mirror.retry_after is None else {"Retry-After": mirror.retry_after}
                self._answer(mirror.fail_status, b"busy", **extra)
            elif url.path != "/json/stations/search":
                self._answer(404, b"[]")
            elif mirror.body is not None:
                self._answer(200, mirror.body)
            else:
                ordered = (
                    sorted(mirror.rows, key=lambda r: -int(str(r.get("votes", 0)))) if mirror.ordered else mirror.rows
                )
                start = int(query.get("offset", "0"))
                page = ordered[start : start + int(query.get("limit", "100000"))]
                self._answer(200, json.dumps(page).encode())

        def _answer(self, status: int, body: bytes, **headers: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

    return Handler


@contextmanager
def serve_mirror(mirror: Mirror) -> Generator[Mirror]:
    """``mirror`` answering on an ephemeral loopback port for the duration of the block."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(mirror))
    server.daemon_threads = True
    mirror.base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), name="fake-radio-browser", daemon=True)
    thread.start()
    try:
        yield mirror
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
