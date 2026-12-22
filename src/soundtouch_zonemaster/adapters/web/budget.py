"""How fast the page may turn the speakers: a person's taps and drags, never a loop on the network.

Every volume request moves a speaker the house can hear, writes a log line and may queue a state
save, and the page answers whoever reaches its port. Without a bound one host in the allowed
networks could raise every room by 100 within a second. ``StepBudget`` is a token bucket over both
volume routes together: a step up costs its size, a step down costs 1 (quieter is never a shock,
but it is still a line in the log), and a request it cannot pay for is refused before the house
sees it.

The page's own bar climbs ``MAX_STEP`` (10) every 300 ms, about 33 a second, and a drag to the
bottom sends at most ten steps down at once, so neither ever meets the bound.
"""

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["VOLUME_BURST", "VOLUME_PER_S", "StepBudget"]

VOLUME_PER_S: Final = 40.0
"""What comes back each second: above the page's own climb (about 33), below a whole room in one."""
VOLUME_BURST: Final = 40.0
"""The most that may be spent at once, as four quick taps of the largest step."""


class StepBudget:
    """A token bucket on ``clock``: ``spend(step)`` says whether a volume step may go to the house."""

    def __init__(self, *, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._left = VOLUME_BURST
        self._at = clock()

    def spend(self, step: int) -> bool:
        """Take what ``step`` costs and say True, or take nothing and say False."""
        now = self._clock()
        # A clock that went back (it never should: it is monotonic) refills nothing rather than raising.
        self._left = min(VOLUME_BURST, self._left + max(0.0, now - self._at) * VOLUME_PER_S)
        self._at = now
        cost = float(step) if step > 0 else 1.0
        if cost > self._left:
            return False
        self._left -= cost
        return True
