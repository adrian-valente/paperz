"""In-process concurrency and rate limiting for LLM calls (design §12; T16).

Two gates, both in-process:

- :class:`ParallelGate` — a resizable asyncio semaphore per provider (``llm.max_parallel``,
  default 4). It is resizable because the limit is a runtime setting: :meth:`ParallelGate.set_limit`
  wakes waiters so they re-check against the new limit.
- :class:`TokenBucket` — a requests-per-second token bucket (``llm.requests_per_s``). The
  cross-process version would be the Postgres bucket in :mod:`paperz.core.ratelimit`, but
  ``RateLimitRepo.acquire`` is keyed by ``SourceName`` only (the ``rate_limit_buckets.source``
  column is the ``source_name`` PG enum), so it cannot take an arbitrary bucket name like
  ``"llm"``. Until the contract/column is widened (see the T16 HANDOFF "Requests"), this
  in-process bucket enforces the RPS limit within one worker; the queue runs one paper at a time
  (§6.7), so one process is the common case.

Both take an injectable clock and sleep, so tests run them against a fake clock with a recording
sleep — no real waiting.
"""

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime

from paperz.core.http import utcnow

__all__ = ["LlmThrottle", "ParallelGate", "TokenBucket", "provider_of"]

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]


def provider_of(model: str) -> str:
    """The provider segment of a LiteLLM model id, e.g. ``"mistral/mistral-large-4"`` ->
    ``"mistral"``."""
    return model.split("/", 1)[0] if "/" in model else model


class ParallelGate:
    """A resizable asyncio semaphore: at most ``limit`` holders of :meth:`slot` at a time."""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._cond = asyncio.Condition()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        return self._active

    async def set_limit(self, limit: int) -> None:
        """Resize (``llm.max_parallel`` changed at runtime); waiters re-check on wake."""
        async with self._cond:
            self._limit = max(1, int(limit))
            self._cond.notify_all()

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._cond:
            while self._active >= self._limit:
                await self._cond.wait()
            self._active += 1
        try:
            yield
        finally:
            async with self._cond:
                self._active -= 1
                self._cond.notify_all()


class TokenBucket:
    """An in-process token bucket: ``rate_per_s`` tokens refill continuously, capacity ``burst``.

    :meth:`acquire` blocks (via the injected sleep) until one whole token is available. The epsilon
    on the sleep guarantees forward progress with a fake clock (see
    :func:`paperz.core.ratelimit.acquire_token`).
    """

    def __init__(
        self,
        rate_per_s: float,
        burst: int | None = None,
        *,
        clock: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if rate_per_s <= 0:
            raise ValueError(f"rate_per_s must be positive, got {rate_per_s}")
        self.rate_per_s = float(rate_per_s)
        self.burst = float(burst if burst is not None else max(1, math.ceil(rate_per_s)))
        self._tokens = self.burst
        self._updated = clock()
        self._clock = clock
        self._sleep = sleep

    def set_rate(self, rate_per_s: float) -> None:
        """Change the refill rate at runtime. The capacity tracks the rate (about one second
        worth of burst) and the current tokens are clamped to it, so lowering the rate also
        lowers the burst immediately."""
        if rate_per_s <= 0:
            raise ValueError(f"rate_per_s must be positive, got {rate_per_s}")
        self.rate_per_s = float(rate_per_s)
        self.burst = max(1.0, math.ceil(self.rate_per_s))
        self._tokens = min(self._tokens, self.burst)

    async def acquire(self) -> None:
        while True:
            now = self._clock()
            elapsed = (now - self._updated).total_seconds()
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate_per_s)
            self._updated = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return
            wait_s = (1.0 - self._tokens) / self.rate_per_s
            await self._sleep(wait_s + 2e-6)


class LlmThrottle:
    """The per-call gate: one :class:`ParallelGate` per provider + one shared RPS
    :class:`TokenBucket`. :meth:`slot` applies the limits from the current
    :class:`~paperz.llm.settings.LlmRuntimeSettings`, so a settings change applies on the next
    call."""

    def __init__(
        self,
        *,
        clock: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
        default_rate_per_s: float = 1.0,
        default_max_parallel: int = 4,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._gates: dict[str, ParallelGate] = {}
        self._bucket = TokenBucket(
            default_rate_per_s,
            burst=max(1, math.ceil(default_rate_per_s)),
            clock=clock,
            sleep=sleep,
        )
        self._default_max_parallel = default_max_parallel

    @property
    def bucket(self) -> TokenBucket:
        return self._bucket

    def gate(self, provider: str) -> ParallelGate:
        gate = self._gates.get(provider)
        if gate is None:
            gate = ParallelGate(self._default_max_parallel)
            self._gates[provider] = gate
        return gate

    @asynccontextmanager
    async def slot(
        self, provider: str, *, max_parallel: int, requests_per_s: float
    ) -> AsyncIterator[None]:
        """Hold one RPS token and one provider-parallel slot for the duration of a provider call."""
        gate = self.gate(provider)
        if gate.limit != max_parallel:
            await gate.set_limit(max_parallel)
        self._bucket.set_rate(requests_per_s)
        await self._bucket.acquire()
        async with gate.slot():
            yield
