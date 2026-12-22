"""How often the page may speak in the service's log: never more than a person can read.

The page answers whoever reaches its port, so everything it would log per request is something a
host on the network decides the rate of. Both limits here hold what they keep to a fixed size: a
refused address is named once and at most ``MAX_REFUSED_PEERS`` of them, and a failure is said
at most once per code per ``window_s``, with the count of the ones held back. A browser over the
volume bound is such a code, at most ``MAX_REFUSED_PEERS`` of them within one window.
"""

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["MAX_REFUSED_PEERS", "OncePer", "RefusedPeers"]

MAX_REFUSED_PEERS: Final = 64
"""More refused addresses than a house network has hosts; past it one line says the rest go unnamed."""


class RefusedPeers:
    """The refused addresses already named, so each is named once; the set stops growing at the cap."""

    def __init__(self) -> None:
        self._named: set[str] = set()
        self._full = False

    def line_for(self, peer: str | None) -> str | None:
        """The line to log for a refusal of ``peer``, or None when it was said already."""
        shown = peer or "an unknown address"
        if shown in self._named or self._full:
            return None
        if len(self._named) == MAX_REFUSED_PEERS:
            self._full = True
            return "page: further refused peers not logged"
        self._named.add(shown)
        return f"page: refused {shown}, outside web.allowed_subnets"


class OncePer:
    """At most one line per code per ``window_s`` seconds on ``clock``.

    Every code said is kept, so the codes are a closed set; one a host on the network chooses, its
    address say, goes through ``code_within`` first.
    """

    def __init__(self, *, window_s: float, clock: Callable[[], float]) -> None:
        self._window_s = window_s
        self._clock = clock
        self._said_at: dict[str, float] = {}
        self._held: dict[str, int] = {}

    def admit(self, code: str) -> int | None:
        """None to stay quiet; else how many lines of ``code`` were held back since the last one said."""
        now = self._clock()
        said = self._said_at.get(code)
        if said is not None and now - said < self._window_s:
            self._held[code] = self._held.get(code, 0) + 1
            return None
        self._said_at[code] = now
        return self._held.pop(code, 0)

    def code_within(self, code: str, *, most: int, others: str) -> str:
        """``code``, or ``others`` in its place while ``most`` codes are kept: a bound on lines and on memory.

        A code whose window is over is forgotten to make room, and what it held back goes uncounted.
        """
        if code in self._said_at or len(self._said_at) < most:
            return code
        now = self._clock()
        for old in [kept for kept, said in self._said_at.items() if now - said >= self._window_s]:
            del self._said_at[old]
            self._held.pop(old, None)
        return code if len(self._said_at) < most else others
