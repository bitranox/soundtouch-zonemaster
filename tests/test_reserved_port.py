"""The reserved test port: outside the system's own range, held against every other reservation."""

import socket
from pathlib import Path

from fake_stations import refused_url
from reserved_port import PORTS, ReservedPort, reservation


def _system_range_floor() -> int:
    """The lowest port Linux hands out for ``bind(0)`` here; the reserved range must stay below it."""
    low, _high = Path("/proc/sys/net/ipv4/ip_local_port_range").read_text(encoding="ascii").split()
    return int(low)


def _refused(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        try:
            client.connect(("127.0.0.1", port))
        except ConnectionRefusedError:
            return True
        return False


def test_the_reserved_range_lies_below_the_ports_the_system_hands_out() -> None:
    assert PORTS.stop <= _system_range_floor()


def test_a_held_port_is_refused_to_every_other_reservation_and_free_again_after() -> None:
    with ReservedPort() as held:
        assert held.port in PORTS
        assert reservation(held.port) is None
    again = reservation(held.port)
    assert again is not None
    again.close()


def test_a_held_port_refuses_connects_and_still_takes_the_tests_own_listener() -> None:
    with ReservedPort() as held:
        assert _refused(held.port)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(("127.0.0.1", held.port))
            server.listen()
            with socket.create_connection(("127.0.0.1", held.port), timeout=2):
                pass


def test_a_refused_url_names_a_port_nothing_else_can_take() -> None:
    port = int(refused_url(host="127.0.0.1").rsplit(":", 1)[1].split("/", 1)[0])
    assert port < _system_range_floor(), "a port the system hands out can go to another test's server"
    assert reservation(port) is None
    assert _refused(port)


def test_a_refused_url_names_the_same_port_every_time() -> None:
    assert len({refused_url(host="127.0.0.1") for _ in range(3)}) == 1
