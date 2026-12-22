"""Real radio stations on the loopback, for the station library's stream check and its curator.

One ``ThreadingHTTPServer`` on an ephemeral port (never a fixed one: the suite's fixed ports belong
to the master's tests) serving each way a station can answer:

``/mp3`` ``/aac``     the repo's frame fixtures, looped for as long as the client reads
``/slow-mp3``        ``/mp3`` after ``delay_s``; how many wait at once is counted (``most_waiting``)
``/moved``           a 302 to ``/mp3``
``/list.pls``        a Shoutcast playlist naming ``/aac``, which the master resolves before it plays
``/html``            20 KB of a web page
``/page.m3u``        a web page under a playlist address, one line of it holding ``http``; it sets a cookie
``/page.json``       a playback descriptor whose ``streamUrl`` is that web-page line; it sets a cookie
``/short``           2000 bytes of MP3, then the connection closes
``/stall``           1000 bytes of MP3, then nothing until the server stops
``/late-mp3``        the headers at once, then nothing for ``late_s``, then ``/mp3``
``/noise``           zero bytes, which hold no frame, for as long as the client reads
``/gone-quiet``      ``/mp3`` until ``gone_quiet`` is set, the web page of ``/html`` after
``/quiet-then-held``  the web page of ``/html`` until ``held`` is set, the headers and then nothing after
``/gzip-mp3``        the MP3 fixture once, gzip-compressed (``Content-Encoding: gzip``)
``/gzip-bomb``       ``BOMB_BYTES`` zero bytes gzip-compressed into a small body, as audio
``/gzip-bomb.m3u``   the same body under a playlist content type
``/coded-none-mp3``   ``/mp3`` under ``Content-Encoding: none``, a coding httpx does not decode
``/coded-odd-mp3``    ``/mp3`` under ``Content-Encoding: x-odd, identity``, both passed through undecoded
``/icy``             a Shoutcast v1 ``ICY 200 OK`` status line, which is not HTTP
``/to-loopback``     a 302 to ``/mp3`` under the LITERAL loopback address
``/to-m3u8``         a 302 to ``/chunks.m3u8``, which answers MP3 under an HLS address
``/hls-type``        MP3 under an HLS content type
``/live.m3u``        an HLS media playlist served as a plain m3u, naming ``/aac`` as its segment
``/hls-as-audio``    an HLS playlist served as audio
``/to-bad-host``     a 302 to a host with an empty DNS label (``BAD_HOST``)
``/bad-host.pls``    a Shoutcast playlist naming a host with a label over 63 characters (``LONG_LABEL_HOST``)
``/to-far-port``     a 302 to ``/mp3`` on port ``OUT_OF_RANGE_PORT``
``/far-port.pls``    a Shoutcast playlist naming ``/aac`` on port ``OUT_OF_RANGE_PORT`` first, then ``/aac``
``/to-bad-a-label``  a 302 to ``/mp3`` under a host whose ``xn--`` label is no valid A-label (``BAD_A_LABEL_HOST``)
``/bad-a-label.pls`` a Shoutcast playlist naming ``/aac`` under ``BAD_A_LABEL_HOST`` first, then ``/aac``
``/idna.pls``        a Shoutcast playlist naming ``/aac`` under ``IDNA_HOST``, a valid A-label
anything else        404

Every path asked for is recorded in ``asked``, and the ``Accept-Encoding`` each request carried in
``accept_encodings`` (an empty string for none). The stations listen on the loopback but are named
``STATIONS_NAME`` by default: the stream check refuses a literal loopback host on every hop, so a
test reaches them through ``loopback_resolver`` and an address policy that allows the loopback.
``refused_url()`` names a loopback port nothing listens on, under the name it is given.
"""

import atexit
import contextlib
import functools
import gzip
import ipaddress
import json
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reserved_port import ReservedPort

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MP3 = (FIXTURES / "technikumcity-24k.mp3").read_bytes()
AAC = (FIXTURES / "superfly-24k.aac").read_bytes()
_CHUNK = 4096

STATIONS_NAME = "stations.test"
"""The DNS name the loopback stations are reached under. ``.test`` is reserved (RFC 2606) and never
resolves for real; ``loopback_resolver`` answers it."""

LOOPBACK = ipaddress.IPv4Address("127.0.0.1")

BAD_HOST = "a..b.example.com"
"""A host with an empty label: the system resolver cannot even encode it (``UnicodeError``, a ValueError)."""
LONG_LABEL_HOST = "x" * 64 + ".example.com"
"""A host with a label over 63 characters, which the system resolver refuses the same way."""
OUT_OF_RANGE_PORT = 99999
"""A port httpx reads as a number but no socket can be connected to (asyncio raises ``OverflowError``)."""
BAD_A_LABEL_HOST = "xn--zz.example"
"""A host whose first label starts ``xn--`` and is no valid A-label: httpx decodes such a host when
it is read, and idna raises ``IDNAError`` (a ``UnicodeError``, not ``httpx.InvalidURL``)."""
IDNA_HOST = "xn--bcher-kva.example"
"""A valid A-label (the German word for books, its u with umlaut written as punycode): httpx reads it."""


class Stations:
    """What the server shares with the test: its address, what was asked of it, and the switch that ends every stall."""

    def __init__(self, base: str, port: int) -> None:
        self.base = base
        self.port = port
        self.delay_s = 0.0
        self.late_s = 0.0
        self.stopping = threading.Event()
        self.asked: list[str] = []
        self.accept_encodings: list[str] = []
        self.gone_quiet = False
        self.held = False
        self.most_waiting = 0
        self._waiting = 0
        self._lock = threading.Lock()

    def url(self, path: str) -> str:
        return f"{self.base}{path}"

    def url_on_port(self, port: int, path: str) -> str:
        """``path`` under the stations' own name, on ``port`` instead of the one they listen on."""
        return f"{self.base.rpartition(':')[0]}:{port}{path}"

    def record(self, path: str, *, accept_encoding: str = "") -> None:
        with self._lock:
            self.asked.append(path)
            self.accept_encodings.append(accept_encoding)

    def wait_counted(self) -> None:
        """Hold the answer back ``delay_s``, counting how many answers are held back at once."""
        with self._lock:
            self._waiting += 1
            self.most_waiting = max(self.most_waiting, self._waiting)
        try:
            self.stopping.wait(self.delay_s)
        finally:
            with self._lock:
                self._waiting -= 1


def _handler(stations: Stations) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class names it
            """Quiet: a test reads verdicts, not an access log."""

        def do_GET(self) -> None:
            stations.record(self.path, accept_encoding=self.headers.get("Accept-Encoding", ""))
            route = _ROUTES.get(self.path, _missing)
            # A check reads what it needs and hangs up, as it does with every live station.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                route(self, stations)

        def start(self, status: int, content_type: str, **headers: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()

        def loop(self, body: bytes) -> None:
            while not stations.stopping.is_set():
                for at in range(0, len(body), _CHUNK):
                    self.wfile.write(body[at : at + _CHUNK])

    return Handler


def _mp3(h: Any, _s: Stations) -> None:
    h.start(200, "audio/mpeg")
    h.loop(MP3)


def _aac(h: Any, _s: Stations) -> None:
    h.start(200, "audio/aac")
    h.loop(AAC)


def _slow_mp3(h: Any, s: Stations) -> None:
    s.wait_counted()
    _mp3(h, s)


def _moved(h: Any, s: Stations) -> None:
    h.start(302, "text/plain", Location=s.url("/mp3"))


def _pls(h: Any, s: Stations) -> None:
    h.start(200, "audio/x-scpls")
    h.wfile.write(f"[playlist]\nNumberOfEntries=1\nFile1={s.url('/aac')}\n".encode())


def _html(h: Any, _s: Stations) -> None:
    h.start(200, "text/html; charset=utf-8")
    h.wfile.write(b"<!DOCTYPE html><html><body>" + b"<p>Listen live on our website!</p>" * 600 + b"</body></html>")


WEB_PAGE_META = '<meta http-equiv="X-UA-Compatible" content="IE=edge">'
"""A web page's line that holds ``http`` and is no URL; a playlist reader must not follow it."""


def _page_m3u(h: Any, _s: Stations) -> None:
    # It sets a cookie, as many pages do: with a cookie in the client's jar, httpx hands every new
    # request to urllib's cookie code, which raises a plain ValueError for a URL with no scheme.
    h.start(200, "text/html; charset=utf-8", **{"Set-Cookie": "session=1; Path=/"})
    h.wfile.write(
        f"<!DOCTYPE html>\n<html>\n<head>\n{WEB_PAGE_META}\n</head>\n<body>Not here</body>\n</html>\n".encode()
    )


def _page_json(h: Any, _s: Stations) -> None:
    h.start(200, "application/json", **{"Set-Cookie": "session=1; Path=/"})
    h.wfile.write(json.dumps({"audio": {"streamUrl": WEB_PAGE_META}}).encode())


def _short(h: Any, _s: Stations) -> None:
    h.start(200, "audio/mpeg")
    h.wfile.write(MP3[:2000])


def _stall(h: Any, s: Stations) -> None:
    h.start(200, "audio/mpeg")
    h.wfile.write(MP3[:1000])
    h.wfile.flush()
    s.stopping.wait()


def _late_mp3(h: Any, s: Stations) -> None:
    h.start(200, "audio/mpeg")
    h.wfile.flush()
    if s.stopping.wait(s.late_s):
        return
    h.loop(MP3)


def _gone_quiet(h: Any, s: Stations) -> None:
    if s.gone_quiet:
        _html(h, s)
    else:
        _mp3(h, s)


def _quiet_then_held(h: Any, s: Stations) -> None:
    if not s.held:
        _html(h, s)
        return
    h.start(200, "audio/mpeg")
    h.wfile.flush()
    s.stopping.wait()


BOMB_BYTES = 64 * 1024 * 1024
"""What ``/gzip-bomb`` inflates to: a decoder that inflates one raw read whole holds tens of MB."""


@functools.cache
def gzip_bomb() -> bytes:
    """``BOMB_BYTES`` zero bytes gzip-compressed (about 64 KB), built once, on first use."""
    return gzip.compress(bytes(BOMB_BYTES), compresslevel=9)


def _gzipped(h: Any, content_type: str, body: bytes) -> None:
    h.start(200, content_type, **{"Content-Encoding": "gzip", "Content-Length": str(len(body))})
    h.wfile.write(body)


def _gzip_mp3(h: Any, _s: Stations) -> None:
    _gzipped(h, "audio/mpeg", gzip.compress(MP3))


def _gzip_bomb(h: Any, _s: Stations) -> None:
    _gzipped(h, "audio/mpeg", gzip_bomb())


def _gzip_bomb_m3u(h: Any, _s: Stations) -> None:
    _gzipped(h, "audio/x-mpegurl", gzip_bomb())


def _coded_none_mp3(h: Any, _s: Stations) -> None:
    h.start(200, "audio/mpeg", **{"Content-Encoding": "none"})
    h.loop(MP3)


def _coded_odd_mp3(h: Any, _s: Stations) -> None:
    h.start(200, "audio/mpeg", **{"Content-Encoding": "x-odd, identity"})
    h.loop(MP3)


def _noise(h: Any, _s: Stations) -> None:
    h.start(200, "audio/mpeg")
    h.loop(bytes(_CHUNK))


def _icy(h: Any, _s: Stations) -> None:
    h.wfile.write(b"ICY 200 OK\r\nicy-name: Example\r\ncontent-type: audio/mpeg\r\n\r\n")
    h.loop(MP3)


def _to_loopback(h: Any, s: Stations) -> None:
    h.start(302, "text/plain", Location=f"http://127.0.0.1:{s.port}/mp3")


def _to_m3u8(h: Any, s: Stations) -> None:
    h.start(302, "text/plain", Location=s.url("/chunks.m3u8"))


def _hls_type(h: Any, _s: Stations) -> None:
    h.start(200, "application/x-mpegurl")
    h.loop(MP3)


def _hls_playlist(s: Stations) -> bytes:
    return f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n#EXTINF:10.0,\n{s.url('/aac')}\n".encode()


def _live_m3u(h: Any, s: Stations) -> None:
    h.start(200, "audio/x-mpegurl")
    h.wfile.write(_hls_playlist(s))


def _hls_as_audio(h: Any, s: Stations) -> None:
    h.start(200, "audio/aacp")
    h.wfile.write(_hls_playlist(s))


def _to_bad_host(h: Any, _s: Stations) -> None:
    h.start(302, "text/plain", Location=f"http://{BAD_HOST}/mp3")


def _bad_host_pls(h: Any, _s: Stations) -> None:
    h.start(200, "audio/x-scpls")
    h.wfile.write(f"[playlist]\nNumberOfEntries=1\nFile1=http://{LONG_LABEL_HOST}/aac\n".encode())


def _to_far_port(h: Any, s: Stations) -> None:
    h.start(302, "text/plain", Location=s.url_on_port(OUT_OF_RANGE_PORT, "/mp3"))


def _far_port_pls(h: Any, s: Stations) -> None:
    h.start(200, "audio/x-scpls")
    entries = f"File1={s.url_on_port(OUT_OF_RANGE_PORT, '/aac')}\nFile2={s.url('/aac')}\n"
    h.wfile.write(f"[playlist]\nNumberOfEntries=2\n{entries}".encode())


def _to_bad_a_label(h: Any, s: Stations) -> None:
    h.start(302, "text/plain", Location=f"http://{BAD_A_LABEL_HOST}:{s.port}/mp3")


def _bad_a_label_pls(h: Any, s: Stations) -> None:
    h.start(200, "audio/x-scpls")
    entries = f"File1=http://{BAD_A_LABEL_HOST}:{s.port}/aac\nFile2={s.url('/aac')}\n"
    h.wfile.write(f"[playlist]\nNumberOfEntries=2\n{entries}".encode())


def _idna_pls(h: Any, s: Stations) -> None:
    h.start(200, "audio/x-scpls")
    h.wfile.write(f"[playlist]\nNumberOfEntries=1\nFile1=http://{IDNA_HOST}:{s.port}/aac\n".encode())


def _missing(h: Any, _s: Stations) -> None:
    h.start(404, "text/plain")
    h.wfile.write(b"no such station")


_ROUTES: dict[str, Callable[[Any, Stations], None]] = {
    "/mp3": _mp3,
    # A stream at a path shaped like the legacy station document: only provenance tells it apart.
    "/custom/v1/playback/live": _mp3,
    "/aac": _aac,
    "/slow-mp3": _slow_mp3,
    "/moved": _moved,
    "/list.pls": _pls,
    "/html": _html,
    "/page.m3u": _page_m3u,
    "/page.json": _page_json,
    "/short": _short,
    "/stall": _stall,
    "/late-mp3": _late_mp3,
    "/noise": _noise,
    "/gone-quiet": _gone_quiet,
    "/quiet-then-held": _quiet_then_held,
    "/gzip-mp3": _gzip_mp3,
    "/gzip-bomb": _gzip_bomb,
    "/gzip-bomb.m3u": _gzip_bomb_m3u,
    "/coded-none-mp3": _coded_none_mp3,
    "/coded-odd-mp3": _coded_odd_mp3,
    "/icy": _icy,
    "/to-loopback": _to_loopback,
    "/to-m3u8": _to_m3u8,
    "/chunks.m3u8": _mp3,
    "/hls-type": _hls_type,
    "/live.m3u": _live_m3u,
    "/hls-as-audio": _hls_as_audio,
    "/to-bad-host": _to_bad_host,
    "/bad-host.pls": _bad_host_pls,
    "/to-far-port": _to_far_port,
    "/far-port.pls": _far_port_pls,
    "/to-bad-a-label": _to_bad_a_label,
    "/bad-a-label.pls": _bad_a_label_pls,
    "/idna.pls": _idna_pls,
}


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256
    """The default backlog of 5 drops connects when a test opens more than a hundred checks at once."""


@contextmanager
def serve_stations(*, host: str = STATIONS_NAME) -> Generator[Stations]:
    """The stations, up for the duration of the block; every stall is released on the way out.

    They always listen on the loopback; ``host`` is only the name their URLs carry.
    """
    server = _Server(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = int(server.server_address[1])
    stations = Stations(f"http://{host}:{port}", port)
    server.RequestHandlerClass = _handler(stations)
    thread = threading.Thread(target=server.serve_forever, name="fake-stations", daemon=True)
    thread.start()
    try:
        yield stations
    finally:
        stations.stopping.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@functools.cache
def _refusing_port() -> int:
    """One reserved port per test process, held until it exits, on which nothing ever listens.

    A port the system chose and gave back could go to the next server that asks for a free one,
    such as a fake station of another test or worker, and the "refused" address would answer.
    """
    reserved = ReservedPort()
    atexit.register(reserved.close)
    return reserved.port


def refused_url(*, host: str) -> str:
    """A loopback port nothing listens on, under the name ``host``: every connect to it is refused.

    ``STATIONS_NAME`` for a station, which the check reaches through ``loopback_resolver``; the
    literal loopback address for a radio-browser mirror, whose client resolves nothing itself.
    """
    return f"http://{host}:{_refusing_port()}/mp3"


def loopback_resolver(
    answers: dict[str, tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]] | None = None,
) -> Callable[[str, int], Awaitable[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]]]:
    """A resolver for the stream check that knows ``STATIONS_NAME`` (and ``answers``) and nothing else.

    Every other name fails as an unknown one does, so no test can reach real DNS through it. A name
    is first encoded the way ``getaddrinfo`` encodes it before it asks anybody, so a name with an
    empty label or one over 63 characters raises ``UnicodeError`` here exactly as it does there
    (``tests/test_stations_check.py::test_the_system_resolver_cannot_encode_a_bad_dns_name``).
    """
    known = {STATIONS_NAME: (LOOPBACK,), **(answers or {})}

    async def resolve(host: str, _port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
        host.encode("idna")
        if host not in known:
            raise socket.gaierror(socket.EAI_NONAME, f"{host} is not known to the test")
        return known[host]

    return resolve
