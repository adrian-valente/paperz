"""The per-user rate limit of the MCP server: a small in-process token bucket keyed by user id.

120 tool calls per minute per user (``MCP_RATE_LIMIT_PER_MINUTE``): the bucket holds at most that
many tokens and refills continuously, so a burst up to the cap is allowed and the steady-state
rate is the cap per minute. Over the limit the caller gets the seconds to wait (the retry hint),
never an exception.
"""

import time
from collections.abc import Callable, Hashable

#: Tool calls allowed per user per minute on ``/api/v1/mcp``.
MCP_RATE_LIMIT_PER_MINUTE = 120

#: Buckets are pruned once the map grows past this many keys (keys of users long gone).
_PRUNE_ABOVE = 4096


class RateLimiter:
    """Per-key token buckets. ``now`` is injectable so tests can drive the clock."""

    def __init__(
        self,
        capacity: int,
        period_s: float = 60.0,
        *,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        if period_s <= 0:
            raise ValueError("period_s must be positive")
        self.capacity = float(capacity)
        self.refill_per_s = self.capacity / period_s
        self._now = now
        # key -> (tokens, last_seen)
        self._buckets: dict[Hashable, tuple[float, float]] = {}

    def check(self, key: Hashable) -> float | None:
        """Consume one token of ``key``'s bucket. Returns ``None`` when allowed, else how many
        seconds to wait before the next token."""
        now = self._now()
        if len(self._buckets) > _PRUNE_ABOVE:
            self._prune(now)
        tokens, last = self._buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.refill_per_s)
        if tokens >= 1.0:
            self._buckets[key] = (tokens - 1.0, now)
            return None
        self._buckets[key] = (tokens, now)
        return (1.0 - tokens) / self.refill_per_s

    def _prune(self, now: float) -> None:
        """Drop the buckets that have refilled to full by now (their owners are gone)."""
        stale = [
            key
            for key, (tokens, last) in self._buckets.items()
            if tokens + (now - last) * self.refill_per_s >= self.capacity
        ]
        for key in stale:
            del self._buckets[key]

    def tokens_left(self, key: Hashable) -> float:
        """The bucket's current level (test/debug helper)."""
        now = self._now()
        tokens, last = self._buckets.get(key, (self.capacity, now))
        return min(self.capacity, tokens + (now - last) * self.refill_per_s)


def rate_limiter_from_settings(per_minute: int = MCP_RATE_LIMIT_PER_MINUTE) -> RateLimiter:
    """The MCP server's limiter: ``per_minute`` tool calls per user."""
    return RateLimiter(per_minute, 60.0)


__all__ = ["MCP_RATE_LIMIT_PER_MINUTE", "RateLimiter", "rate_limiter_from_settings"]
