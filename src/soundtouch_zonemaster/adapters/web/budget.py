"""How fast the page may turn the speakers: a person's taps and drags, never a loop on the network.

Every volume request moves a speaker the house can hear, writes a log line and may queue a state
save, and the page answers whoever reaches its port. Without a bound one host in the allowed
networks could raise every room by 100 within a second. ``PeerBudgets`` keeps one token bucket per
browser (the TCP peer address), over both volume routes together: a step up costs its size, a step
down costs 1 (quieter is never a shock, but it is still a line in the log), and a request its
browser's bucket cannot pay for is refused before the house sees it.

The bucket is per browser because the page's own bar climbs ``MAX_STEP`` (10) every 300 ms, about
33 a second, and a drag to the bottom sends at most ten steps down at once, so one browser never
meets the bound; two climbing at once (two phones, or the house bar on one and a speaker bar on
another) would empty a shared bucket in a second and a half, and one host over the rate would make
every other page answer busy.

At most ``MAX_PEERS`` buckets are kept, so the memory does not grow with the number of addresses
that ask. A bucket full again is dropped first, since a new browser gets exactly that; past those,
the browser seen least recently. An address pushed out that way comes back with a full bucket,
which gives a host that cycles through more than ``MAX_PEERS`` addresses of the allowed networks
more than one bucket's worth: the bound is per browser, not for the house.
"""

from collections import OrderedDict
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["MAX_PEERS", "VOLUME_BURST", "VOLUME_PER_S", "PeerBudgets"]

VOLUME_PER_S: Final = 40.0
"""What comes back each second: above the page's own climb (about 33), below a whole room in one."""
VOLUME_BURST: Final = 40.0
"""The most that may be spent at once, as four quick taps of the largest step."""
MAX_PEERS: Final = 64
"""The most browsers a bucket is kept for at once; far above the phones and tablets of one house."""


class _Bucket:
    """One browser's tokens, as they stood at ``at``."""

    __slots__ = ("at", "left")

    def __init__(self, *, at: float) -> None:
        self.left = VOLUME_BURST
        self.at = at

    def refill(self, now: float) -> None:
        # A clock that went back (it never should: it is monotonic) refills nothing rather than raising.
        self.left = min(VOLUME_BURST, self.left + max(0.0, now - self.at) * VOLUME_PER_S)
        self.at = now


class PeerBudgets:
    """Token buckets on ``clock``, one per browser: ``spend(peer, step)`` says whether a step may go to the house."""

    def __init__(self, *, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()

    def spend(self, peer: str, step: int) -> bool:
        """Take what ``step`` costs from ``peer``'s bucket and say True, or take nothing and say False."""
        now = self._clock()
        bucket = self._buckets.get(peer)
        if bucket is None:
            self._make_room(now)
            bucket = _Bucket(at=now)
            self._buckets[peer] = bucket
        else:
            self._buckets.move_to_end(peer)  # seen now, refused or not
        bucket.refill(now)
        cost = float(step) if step > 0 else 1.0
        if cost > bucket.left:
            return False
        bucket.left -= cost
        return True

    def __len__(self) -> int:
        """How many browsers a bucket is kept for: never more than ``MAX_PEERS``."""
        return len(self._buckets)

    def _make_room(self, now: float) -> None:
        """Bring the buckets below ``MAX_PEERS``: the full ones first, then the least recently seen."""
        if len(self._buckets) < MAX_PEERS:
            return
        for peer, bucket in list(self._buckets.items()):
            bucket.refill(now)
            if bucket.left >= VOLUME_BURST:
                del self._buckets[peer]
        while len(self._buckets) >= MAX_PEERS:
            self._buckets.popitem(last=False)
