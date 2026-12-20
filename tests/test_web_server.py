"""uvicorn on the service's loop: no signal handlers of its own, a bounded stop, a clear bind failure."""

import asyncio
import logging
import signal
import socket
import sys
from typing import TYPE_CHECKING

import httpx
import pytest
from lib_cli_exit_tools import SigIntInterrupt
from reserved_port import PORTS, ReservedPort, reservation
from test_web_app import STATION_ID, FakeHouse

from soundtouch_zonemaster.adapters.web.server import HEAD_TIMEOUT_S, UVICORN_LOGGERS, open_page_server
from soundtouch_zonemaster.application.errors import PageServerError
from soundtouch_zonemaster.application.ports import PAGE_STOP_BOUND_S
from soundtouch_zonemaster.domain.webaccess import AllowedSubnets, PageAddress

if TYPE_CHECKING:
    from collections.abc import Iterator

LOOPBACK = AllowedSubnets.parse(["127.0.0.0/8"])
FULL = 16
"""The page server's connection limit: uvicorn answers 503 once this many are open, the asking one included.

So ``FULL - 1`` idle connections are enough to turn every later request away."""
ELSEWHERE = AllowedSubnets.parse(["192.0.2.0/24"])


def _at(port: int) -> PageAddress:
    return PageAddress(host="127.0.0.1", port=port)


_HELD: list[ReservedPort] = []
"""The ports this test reserved; given back when it ends."""


@pytest.fixture(autouse=True)
def _ports_given_back() -> Iterator[None]:
    yield
    while _HELD:
        _HELD.pop().close()


def _free_port() -> int:
    """A port no other worker can take before this test's page server listens on it.

    A port the system chose and the probe gave back can go to another worker's page server in
    between, and ``_until_listening`` would then find that server and the test would drive it.
    """
    reserved = ReservedPort()
    _HELD.append(reserved)
    return reserved.port


def test_a_free_port_stays_reserved_until_the_test_ends() -> None:
    port = _free_port()
    assert port in PORTS, "a port the system hands out can go to another worker's page server"
    assert reservation(port) is None


async def _until_listening(port: int) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10
    while loop.time() < deadline:
        try:
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.02)
            continue
        writer.close()
        await writer.wait_closed()
        return
    pytest.fail(f"nothing listened on {port} within 10 s")


async def _stopped_within(task: asyncio.Task[None], seconds: float) -> None:
    """Wait for the cancelled ``task`` at most ``seconds``: a stop that hangs fails here, not by timeout."""
    done, _ = await asyncio.wait({task}, timeout=seconds)
    assert done, f"the page server was still stopping {seconds:g} s after the cancel"


async def test_serving_leaves_the_sigint_handler_alone() -> None:
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    await _until_listening(port)
    try:
        assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


async def test_it_names_its_address_once_it_listens() -> None:
    port = _free_port()
    logs: list[str] = []
    server = open_page_server(
        address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert [line for line in logs if line.startswith("page: http")] == [
        f"page: http://127.0.0.1:{port}/ for 127.0.0.0/8"
    ]


async def test_a_sigint_while_serving_reaches_the_handler_the_service_installed() -> None:
    hits: list[int] = []
    previous = signal.signal(signal.SIGINT, lambda number, _frame: hits.append(number))
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0)
        assert hits == [signal.SIGINT]
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        signal.signal(signal.SIGINT, previous)


async def test_it_answers_over_real_tcp() -> None:
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            answer = await client.get("/api/v1/status")
        assert answer.status_code == 200
        assert "server" not in answer.headers
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_stop_is_bounded_with_a_connection_held_open() -> None:
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    await _until_listening(port)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"GET /api/v1/status HTTP/1.1\r\nHost: x\r\n")  # never finished
    await writer.drain()
    loop = asyncio.get_running_loop()
    started = loop.time()
    task.cancel()
    await _stopped_within(task, PAGE_STOP_BOUND_S + 0.5)
    assert loop.time() - started <= PAGE_STOP_BOUND_S + 0.5
    writer.close()


async def test_the_stop_is_bounded_with_a_request_waiting_on_the_house() -> None:
    # A request whose answer never comes (a store that hangs): the stop may not wait for it.
    house = FakeHouse(search_gate=asyncio.Event())
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=house, log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    await _until_listening(port)
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET /api/v1/search?q=abc HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    await writer.drain()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10
    while "search abc" not in house.asked and loop.time() < deadline:
        await asyncio.sleep(0.02)
    assert "search abc" in house.asked
    started = loop.time()
    task.cancel()
    await _stopped_within(task, PAGE_STOP_BOUND_S + 0.5)
    assert loop.time() - started <= PAGE_STOP_BOUND_S + 0.5
    writer.close()
    del reader


async def test_a_stop_before_the_server_listens_leaves_no_socket() -> None:
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    with socket.socket() as again:
        again.bind(("127.0.0.1", port))


async def test_a_port_in_use_is_a_page_server_error_naming_it() -> None:
    # The server says nothing itself: the service names the error in ONE line (65-web.toml's promise).
    logs: list[str] = []
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = int(holder.getsockname()[1])
        server = open_page_server(
            address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
        )
        with pytest.raises(PageServerError, match=f"^cannot listen on 127.0.0.1:{port}: taken$"):
            await asyncio.wait_for(server.serve(), timeout=10)
    assert logs == []


async def test_an_address_this_machine_does_not_have_is_a_page_server_error_naming_it() -> None:
    # 192.0.2.1 (RFC 5737) is on no interface of a test host: the bind fails EADDRNOTAVAIL.
    address = PageAddress(host="192.0.2.1", port=_free_port())
    server = open_page_server(address=address, access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    with pytest.raises(PageServerError, match=f"^cannot listen on 192.0.2.1:{address.port}: "):
        await asyncio.wait_for(server.serve(), timeout=10)


async def _exchange(port: int, request: bytes, *, at: str = "127.0.0.1") -> bytes:
    """Send ``request`` to ``at`` on a fresh connection and read until the server closes it (10 s at most)."""
    reader, writer = await asyncio.open_connection(at, port)
    try:
        writer.write(request)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=10)
    finally:
        writer.close()


async def test_a_refused_peer_gets_one_answer_and_a_closed_connection() -> None:
    port = _free_port()
    logs: list[str] = []
    server = open_page_server(
        address=_at(port), access=ELSEWHERE, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        twice = f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode() * 2
        answer = await _exchange(port, twice)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert answer.startswith(b"HTTP/1.1 403")
    assert answer.count(b"HTTP/1.1") == 1, "a keep-alive connection answered a refused peer twice"
    assert logs.count("page: refused 127.0.0.1, outside web.allowed_subnets") == 1


async def test_a_host_the_page_does_not_answer_to_is_misdirected_over_real_tcp() -> None:
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        answer = await _exchange(port, b"GET /api/v1/status HTTP/1.1\r\nHost: evil.example\r\n\r\n")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert answer.startswith(b"HTTP/1.1 421")


async def test_uvicorn_speaks_into_the_narration_once_a_minute_and_is_put_back_after() -> None:
    before = [(logging.getLogger(name).level, logging.getLogger(name).propagate) for name in UVICORN_LOGGERS]
    port = _free_port()
    logs: list[str] = []
    server = open_page_server(
        address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        assert logging.getLogger("uvicorn.error").level == logging.WARNING
        assert not logging.getLogger("uvicorn.access").isEnabledFor(logging.CRITICAL)
        for _ in range(3):
            await _exchange(port, b"NOT HTTP AT ALL\r\n\r\n")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert [line for line in logs if line.startswith("page: uvicorn:")] == [
        "page: uvicorn: Invalid HTTP request received."
    ]
    after = [(logging.getLogger(name).level, logging.getLogger(name).propagate) for name in UVICORN_LOGGERS]
    assert after == before


async def _status_of_one_request(port: int) -> int:
    """The status line's code for one complete request on a connection of its own."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET /api/v1/channels HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return int(answer.split(b" ", 2)[1])


async def _closed_by_the_server(reader: asyncio.StreamReader, *, within: float) -> bool:
    """Whether the server closed this connection within ``within`` seconds (EOF, or a reset)."""
    try:
        return await asyncio.wait_for(reader.read(), within) == b""
    except TimeoutError:
        return False
    except ConnectionError:
        return True


async def _trickle(writer: asyncio.StreamWriter, head: bytes) -> None:
    """A request head sent one byte every 0.3 s, never finished: every byte is a sign of life."""
    for byte in head:
        try:
            writer.write(bytes([byte]))
            await writer.drain()
        except ConnectionError:
            return
        await asyncio.sleep(0.3)


async def test_connections_that_never_send_a_request_head_are_closed_and_the_page_recovers() -> None:
    """Silent connections fill every slot, and are closed within ``HEAD_TIMEOUT_S``: the page answers again.

    One of them sends its head a byte at a time and never finishes it, which keeps any timer that
    is reset by arriving data from ever firing.
    """
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    loop = asyncio.get_running_loop()
    try:
        await _until_listening(port)
        silent = [await asyncio.open_connection("127.0.0.1", port) for _ in range(FULL - 1)]
        trickling = await asyncio.open_connection("127.0.0.1", port)
        trickle = asyncio.create_task(
            _trickle(trickling[1], b"GET /api/v1/channels HTTP/1.1\r\nHost: 127.0.0.1\r\n" * 4)
        )
        opened = loop.time()
        assert await _status_of_one_request(port) == 503, "the slots are full: the control"

        deadline = opened + HEAD_TIMEOUT_S + 2.0
        status = 503
        while status != 200 and loop.time() < deadline:
            await asyncio.sleep(0.1)
            status = await _status_of_one_request(port)
        recovered = loop.time() - opened
        assert status == 200, f"still {status} {recovered:.1f} s after the silent connections opened"
        assert HEAD_TIMEOUT_S - 0.5 <= recovered <= HEAD_TIMEOUT_S + 1.5, recovered
        closed = [await _closed_by_the_server(reader, within=1.0) for reader, _ in (*silent, trickling)]
        assert all(closed), closed
        trickle.cancel()
        for _, writer in (*silent, trickling):
            writer.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_kept_alive_connection_that_trickles_its_next_head_is_closed() -> None:
    """After an answer the connection is kept for the next request, whose head must come in time too."""
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    loop = asyncio.get_running_loop()
    try:
        await _until_listening(port)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"GET /api/v1/channels HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        assert head.startswith(b"HTTP/1.1 200"), head
        length = int(
            next(line for line in head.split(b"\r\n") if line.lower().startswith(b"content-length:")).split(b":")[1]
        )
        await asyncio.wait_for(reader.readexactly(length), 5)
        answered = loop.time()
        trickle = asyncio.create_task(_trickle(writer, b"GET /api/v1/channels HTTP/1.1\r\nHost: 127.0.0.1\r\n" * 4))
        assert await _closed_by_the_server(reader, within=HEAD_TIMEOUT_S + 1.5)
        assert loop.time() - answered >= HEAD_TIMEOUT_S - 0.5, "closed by the timer, not at once"
        trickle.cancel()
        writer.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_service_stop_raised_into_a_request_ends_serve_with_it() -> None:
    """uvicorn answers whatever a request raises with a 500 and serves on; a service stop must end ``serve``."""
    port = _free_port()
    house = FakeHouse(fail_with=SigIntInterrupt())
    server = open_page_server(address=_at(port), access=LOOPBACK, house=house, log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"GET /api/v1/shelves HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
        done, _ = await asyncio.wait({task}, timeout=PAGE_STOP_BOUND_S + 1.0)
        assert done, "the stop raised into the request was answered and the page served on"
        assert isinstance(task.exception(), SigIntInterrupt), task.exception()
        await asyncio.wait_for(reader.read(), 5)
        writer.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _stalled_put(port: int, *, length: int = 10) -> bytes:
    """A complete request head that declares a body of ``length`` bytes, and none of the body."""
    return (
        f"PUT /api/v1/favourites/{STATION_ID}/style/11 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Content-Length: {length}\r\n\r\n"
    ).encode()


async def _body_trickle(writer: asyncio.StreamWriter) -> None:
    """A declared body sent one byte every 0.3 s: every byte is a sign of life, the body never ends in time."""
    for _ in range(100):
        try:
            writer.write(b"x")
            await writer.drain()
        except ConnectionError:
            return
        await asyncio.sleep(0.3)


@pytest.mark.parametrize("trickled", [False, True], ids=["silent", "trickled"])
async def test_a_body_that_does_not_arrive_in_time_is_refused_and_the_connection_closed(trickled: bool) -> None:
    """The whole body must arrive within ``HEAD_TIMEOUT_S`` of the head: 408, ``Connection: close``, gone."""
    port = _free_port()
    house = FakeHouse()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=house, log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    loop = asyncio.get_running_loop()
    try:
        await _until_listening(port)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_stalled_put(port, length=100 if trickled else 10))
        await writer.drain()
        sent = loop.time()
        trickle = asyncio.create_task(_body_trickle(writer)) if trickled else None
        try:
            answer = await asyncio.wait_for(reader.read(), HEAD_TIMEOUT_S + 1.5)
        except TimeoutError:
            pytest.fail(f"no answer and no close {HEAD_TIMEOUT_S + 1.5:g} s after a head whose body never came")
        elapsed = loop.time() - sent
        if trickle is not None:
            trickle.cancel()
        writer.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    head, _, body = answer.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 408"), head
    assert b"connection: close" in head.lower(), head
    assert body == b'{"ok": false, "error": "timeout"}', body
    assert HEAD_TIMEOUT_S - 0.5 <= elapsed <= HEAD_TIMEOUT_S + 1.5, elapsed
    assert "add" not in house.asked, "a request whose body never came reached its route"


async def test_stalled_bodies_fill_every_slot_and_the_page_recovers() -> None:
    """``FULL - 1`` heads with a body that never comes hold every slot until the body deadline frees them."""
    port = _free_port()
    server = open_page_server(address=_at(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    loop = asyncio.get_running_loop()
    try:
        await _until_listening(port)
        stalled = [await asyncio.open_connection("127.0.0.1", port) for _ in range(FULL - 1)]
        for _, writer in stalled:
            writer.write(_stalled_put(port))
            await writer.drain()
        opened = loop.time()
        await asyncio.sleep(0.2)  # every head parsed, every request waiting on its body
        assert await _status_of_one_request(port) == 503, "the slots are full: the control"

        deadline = opened + HEAD_TIMEOUT_S + 2.0
        status = 503
        while status != 200 and loop.time() < deadline:
            await asyncio.sleep(0.1)
            status = await _status_of_one_request(port)
        recovered = loop.time() - opened
        assert status == 200, f"still {status} {recovered:.1f} s after the stalled bodies began"
        assert HEAD_TIMEOUT_S - 0.5 <= recovered <= HEAD_TIMEOUT_S + 1.5, recovered
        for _, writer in stalled:
            writer.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_peer_that_leaves_mid_body_is_not_acted_on_and_nothing_is_logged() -> None:
    """A body cut short by the peer going away reaches no route, and is no failure worth a line."""
    port = _free_port()
    house = FakeHouse()
    logs: list[str] = []
    server = open_page_server(
        address=_at(port), access=LOOPBACK, house=house, log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_stalled_put(port) + b"xyz")
        await writer.drain()
        await asyncio.sleep(0.2)
        writer.close()
        await asyncio.sleep(1.0)  # the disconnect reaches the waiting request
        assert await _status_of_one_request(port) == 200, "the page serves on"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert "add" not in house.asked, "the route ran on a body the peer never finished"
    assert [line for line in logs if not line.startswith("page: http")] == []


def _everywhere(port: int, *, names: tuple[str, ...] = ()) -> PageAddress:
    """The page of a zone on 127.0.0.1 that listens on every IPv4 address of the machine."""
    return PageAddress.serving(zone_ip="127.0.0.1", listen="0.0.0.0", port=port, names=names)


def _get(host: str) -> bytes:
    return f"GET /api/v1/status HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode()


async def test_a_wildcard_page_names_the_zone_address_and_says_it_listens_everywhere() -> None:
    port = _free_port()
    logs: list[str] = []
    server = open_page_server(
        address=_everywhere(port), access=LOOPBACK, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert [line for line in logs if line.startswith("page: http")] == [
        f"page: http://127.0.0.1:{port}/ (listening on all IPv4 addresses: 0.0.0.0) for 127.0.0.0/8"
    ]


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS answers 127.0.0.2 only once lo0 is given that alias")
async def test_a_wildcard_page_answers_an_allowed_peer_on_another_address_it_is_named_by() -> None:
    """The tailnet case on loopback: 127.0.0.2 stands for an address the zone does not bind."""
    port = _free_port()
    server = open_page_server(
        address=_everywhere(port, names=("127.0.0.2",)), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        elsewhere = await _exchange(port, _get(f"127.0.0.2:{port}"), at="127.0.0.2")
        on_the_zone_address = await _exchange(port, _get(f"127.0.0.1:{port}"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert elsewhere.startswith(b"HTTP/1.1 200"), elsewhere[:80]
    assert on_the_zone_address.startswith(b"HTTP/1.1 200"), on_the_zone_address[:80]


async def test_a_wildcard_page_still_refuses_a_peer_outside_the_subnets() -> None:
    port = _free_port()
    logs: list[str] = []
    server = open_page_server(
        address=_everywhere(port), access=ELSEWHERE, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        answer = await _exchange(port, _get(f"127.0.0.1:{port}"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert answer.startswith(b"HTTP/1.1 403"), answer[:80]
    assert "page: refused 127.0.0.1, outside web.allowed_subnets" in logs


@pytest.mark.parametrize("host", ["0.0.0.0", "0.0.0.0:{port}", "evil.example"])
async def test_a_wildcard_page_misdirects_a_host_naming_the_wildcard(host: str) -> None:
    port = _free_port()
    server = open_page_server(address=_everywhere(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None)
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        answer = await _exchange(port, _get(host.format(port=port)))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert answer.startswith(b"HTTP/1.1 421"), answer[:80]


async def test_a_wildcard_page_binds_beside_a_zone_listening_on_its_own_address() -> None:
    with socket.socket() as zone:
        zone.bind(("127.0.0.1", 0))
        zone.listen()
        zone_port = int(zone.getsockname()[1])
        port = _free_port()
        server = open_page_server(
            address=_everywhere(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None
        )
        task = asyncio.create_task(server.serve())
        try:
            await _until_listening(port)
            answer = await _exchange(port, _get(f"127.0.0.1:{port}"))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert answer.startswith(b"HTTP/1.1 200"), answer[:80]
        assert zone_port != port


@pytest.mark.skipif(sys.platform == "win32", reason="Windows SO_REUSEADDR lets a wildcard bind share a taken port")
async def test_a_wildcard_page_on_the_zone_s_port_is_a_page_server_error_naming_the_wildcard() -> None:
    """Why web.port may not be a zone port even when the page listens elsewhere: the wildcard covers it."""
    with socket.socket() as zone:
        zone.bind(("127.0.0.1", 0))
        zone.listen()
        port = int(zone.getsockname()[1])
        server = open_page_server(
            address=_everywhere(port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None
        )
        with pytest.raises(PageServerError, match=f"^cannot listen on 0.0.0.0:{port}: taken$"):
            await asyncio.wait_for(server.serve(), timeout=10)


def _has_ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


NEEDS_IPV6 = pytest.mark.skipif(not _has_ipv6_loopback(), reason="this machine has no IPv6 loopback")


@NEEDS_IPV6
async def test_a_page_on_every_ipv6_address_answers_ipv4_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """``::`` is every address of both kinds, also where IPv6 sockets refuse IPv4 unless told otherwise."""
    real = socket.socket

    class V6OnlyByDefault(real):
        """A socket as Windows, or Linux with ``bindv6only=1``, hands it out."""

        def __init__(self, family: int = -1, *args: int, **kwargs: int | None) -> None:
            super().__init__(family, *args, **kwargs)
            if self.family == socket.AF_INET6 and kwargs.get("fileno") is None:
                self.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)

    port = _free_port()
    logs: list[str] = []
    address = PageAddress.serving(zone_ip="127.0.0.1", listen="::", port=port, names=("::1",))
    access = AllowedSubnets.parse(["127.0.0.0/8", "::1/128"])
    server = open_page_server(
        address=address, access=access, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    monkeypatch.setattr(socket, "socket", V6OnlyByDefault)
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        over_ipv6 = await _exchange(port, _get(f"[::1]:{port}"), at="::1")
        over_ipv4 = await _exchange(port, _get(f"127.0.0.1:{port}"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert over_ipv6.startswith(b"HTTP/1.1 200"), over_ipv6[:80]
    assert over_ipv4.startswith(b"HTTP/1.1 200"), over_ipv4[:80]
    assert f"page: http://127.0.0.1:{port}/ (listening on all addresses: ::) for 127.0.0.0/8, ::1/128" in logs


@NEEDS_IPV6
async def test_a_refused_ipv4_peer_of_an_ipv6_page_is_named_as_ipv4() -> None:
    port = _free_port()
    logs: list[str] = []
    address = PageAddress.serving(zone_ip="127.0.0.1", listen="::", port=port, names=())
    server = open_page_server(
        address=address, access=ELSEWHERE, house=FakeHouse(), log=lambda _kind, text: logs.append(text)
    )
    task = asyncio.create_task(server.serve())
    try:
        await _until_listening(port)
        answer = await _exchange(port, _get(f"127.0.0.1:{port}"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert answer.startswith(b"HTTP/1.1 403"), answer[:80]
    assert "page: refused 127.0.0.1, outside web.allowed_subnets" in logs


@NEEDS_IPV6
@pytest.mark.skipif(sys.platform == "win32", reason="Windows SO_REUSEADDR lets a second bind share a taken port")
async def test_a_taken_ipv6_port_is_named_with_the_address_in_brackets() -> None:
    with socket.socket(socket.AF_INET6) as other:
        other.bind(("::1", 0))
        other.listen()
        port = int(other.getsockname()[1])
        server = open_page_server(
            address=PageAddress(host="::1", port=port), access=LOOPBACK, house=FakeHouse(), log=lambda _k, _t: None
        )
        with pytest.raises(PageServerError, match=rf"^cannot listen on \[::1\]:{port}: taken$"):
            await asyncio.wait_for(server.serve(), timeout=10)
