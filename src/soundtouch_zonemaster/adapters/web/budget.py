"""How fast the page may turn the speakers: a person's taps and drags, never a loop on the network.

Every volume request moves a speaker the house can hear, writes a log line and may queue a state
save, and the page answers whoever reaches its port. Without a bound one host in the allowed
networks could raise every room by 100 within a second. ``PeerBudgets`` keeps two kinds of token
bucket, over both volume routes together: one per browser, and one for the whole house that only
steps UP pay. A step up costs its size, a step down costs 1 from its browser's bucket and nothing
from the house's (quieter is never a shock, but it is still a line in the log), and a request one
of them cannot pay for is refused before the house sees it, taking nothing from the other.

The bucket is per browser because the page's own bar climbs ``MAX_STEP`` (10) every 300 ms, about
33 a second, and a drag to the bottom sends at most ten steps down at once, so one browser never
meets its own bound; two climbing at once (two phones, or the house bar on one and a speaker bar on
another) would empty a shared bucket in a second and a half, and one host over the rate would make
every other page answer busy. A browser is its address, an IPv6 one in one spelling and an IPv4
address mapped into IPv6 as its IPv4 address. Not an IPv6 /64: every device of a home network
shares one, so keying by it would put all the phones of the house into one bucket again.

The house's bucket is what bounds a host with many addresses (an IPv6 host may hold a whole /64):
each address gets a burst of its own, but every step up of all of them together comes out of one
bucket sized for a few climbs at once.

At most ``MAX_PEERS`` browser buckets are kept, so the memory does not grow with the number of
addresses that ask. A bucket full again is dropped first, since a new browser gets exactly that;
past those, the browser seen least recently, whose level the newcomer takes over, so pushing a spent
bucket out buys no fresh burst.
"""

import ipaddress
from collections import OrderedDict
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["HOUSE_UP_BURST", "HOUSE_UP_PER_S", "MAX_PEERS", "VOLUME_BURST", "VOLUME_PER_S", "PeerBudgets", "browser_of"]

VOLUME_PER_S: Final = 40.0
"""What comes back each second to one browser: above the page's own climb (about 33), below a whole room in one."""
VOLUME_BURST: Final = 40.0
"""The most one browser may spend at once, as four quick taps of the largest step."""
HOUSE_UP_PER_S: Final = 120.0
"""What comes back each second to the whole house, for steps up only.

One climb of the page is ``MAX_STEP`` (10) every 300 ms, 33.3 a second; three at once (two phones
and a tablet, say) are 100 a second, and a fifth more keeps a third climb clear of the bound when
the timers of the three drift. A whole room from 0 to 100 takes a host that owns any number of
addresses at least 0.3 s past the burst below, about as long as one step of a climb."""
HOUSE_UP_BURST: Final = 60.0
"""The most the whole house may be raised at once: six of the largest step, so two climbs that
start together each get their first steps through, and well under the 100 of a whole room."""
MAX_PEERS: Final = 64
"""The most browsers a bucket is kept for at once; far above the phones and tablets of one house."""


class _Bucket:
    """One bucket's tokens, as they stood at ``at``."""

    __slots__ = ("at", "burst", "left", "per_s")

    def __init__(self, *, at: float, burst: float, per_s: float, left: float | None = None) -> None:
        self.burst = burst
        self.per_s = per_s
        self.left = burst if left is None else left
        self.at = at

    def refill(self, now: float) -> None:
        # A clock that went back (it never should: it is monotonic) refills nothing rather than raising.
        self.left = min(self.burst, self.left + max(0.0, now - self.at) * self.per_s)
        self.at = now


class PeerBudgets:
    """Token buckets on ``clock``: ``spend(peer, step)`` says whether a step may go to the house."""

    def __init__(self, *, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._house = _Bucket(at=clock(), burst=HOUSE_UP_BURST, per_s=HOUSE_UP_PER_S)

    def spend(self, peer: str, step: int) -> bool:
        """Take what ``step`` costs from ``peer``'s bucket (and the house's, for a step up) and say True.

        A step either bucket cannot pay for takes nothing from either and says False.
        """
        now = self._clock()
        bucket = self._bucket_for(browser_of(peer), now)
        bucket.refill(now)
        cost = float(step) if step > 0 else 1.0
        if cost > bucket.left:
            return False
        if step > 0:
            self._house.refill(now)
            if cost > self._house.left:
                return False
            self._house.left -= cost
        bucket.left -= cost
        return True

    def __len__(self) -> int:
        """How many browsers a bucket is kept for: never more than ``MAX_PEERS``."""
        return len(self._buckets)

    def _bucket_for(self, browser: str, now: float) -> _Bucket:
        bucket = self._buckets.get(browser)
        if bucket is not None:
            self._buckets.move_to_end(browser)  # seen now, refused or not
            return bucket
        bucket = _Bucket(at=now, burst=VOLUME_BURST, per_s=VOLUME_PER_S, left=self._make_room(now))
        self._buckets[browser] = bucket
        return bucket

    def _make_room(self, now: float) -> float:
        """Bring the buckets below ``MAX_PEERS`` and say what the newcomer starts with.

        The full buckets go first; then the least recently seen, whose level the newcomer takes over.
        """
        if len(self._buckets) < MAX_PEERS:
            return VOLUME_BURST
        for browser, bucket in list(self._buckets.items()):
            bucket.refill(now)
            if bucket.left >= VOLUME_BURST:
                del self._buckets[browser]
        start = VOLUME_BURST
        while len(self._buckets) >= MAX_PEERS:
            _, pushed_out = self._buckets.popitem(last=False)
            start = min(start, pushed_out.left)
        return start


def browser_of(peer: str) -> str:
    """The key of ``peer``'s bucket: an address in one spelling, a mapped IPv4 as its IPv4, anything else itself."""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return peer  # not an address ("an unknown peer"): one bucket for all such
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(address)
