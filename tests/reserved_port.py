"""A loopback TCP port no other test can take while one test uses it.

A test that asks the system for a free port (``bind(("127.0.0.1", 0))``), closes the probe and
then starts a server on the number has given it back in between: the system can hand it to the
next socket that asks for a free one, such as a server of a test in another xdist worker. The test
then waits for "a listener on its port", finds the other test's server and drives that.

So the port comes from below the range the systems choose free ports from (32768 and up on Linux,
49152 and up on macOS and Windows), which no ``bind(0)`` ever returns, and the reservation is a UDP
socket bound to the same number: TCP and UDP ports are separate, so the test's own TCP server can
still listen there and a TCP connect to an unused reserved port is refused, while every other
reservation, in any worker or test run on this machine, fails on it and moves on.
"""

import random
import socket
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import TracebackType

_LOOPBACK = "127.0.0.1"
PORTS = range(20000, 32000)
"""Below every system's range for ports it chooses itself, above the well-known services."""


def reservation(port: int) -> socket.socket | None:
    """Return the socket that reserves ``port`` until it is closed; None when the port is in use or reserved."""
    holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        holder.bind((_LOOPBACK, port))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((_LOOPBACK, port))
    except OSError:
        holder.close()
        return None
    return holder


class ReservedPort:
    """One reserved loopback port, held until ``close``.

    Attributes:
        port: The port number.

    Raises:
        OSError: Every port tried is in use or reserved.
    """

    def __init__(self) -> None:
        for port in random.sample(PORTS, 100):
            holder = reservation(port)
            if holder is not None:
                self.port = port
                self._holder = holder
                return
        raise OSError(f"no free loopback port among 100 tried in {PORTS}")

    def close(self) -> None:
        """Give the port back."""
        self._holder.close()

    def __enter__(self) -> ReservedPort:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


__all__ = ["PORTS", "ReservedPort", "reservation"]
