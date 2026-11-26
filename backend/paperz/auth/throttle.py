"""Login throttling (task T2: "Login attempts by the same email should be throttled (simple,
in-DB or in-memory, documented)").

Implementation: an **in-memory, per-process sliding window** keyed by the normalized email —
after ``MAX_FAILURES`` failed attempts within ``WINDOW``, further login attempts for that email
are rejected with 429 *before* any credential check, so the throttle also blindsides online
guessing. Documented limitations:

- the counter lives in the API process memory, so with several API replicas each replica keeps
  its own counter (paperz runs a single ``api`` replica in the sprint-1 compose stack), and a
  restart resets it;
- it is keyed by email only (not by source IP), as specified — behind a reverse proxy all
  requests share the proxy's IP anyway;
- only *failed* attempts count; a successful login does not reset the window.

The class is deliberately synchronous: it runs on the API's single asyncio event loop, where
no two of these methods interleave (no ``await`` between read and write).
"""

from collections import deque
from datetime import UTC, datetime, timedelta

MAX_FAILURES = 5
WINDOW = timedelta(minutes=10)


class LoginThrottle:
    """Sliding-window failure counter per email."""

    def __init__(self) -> None:
        self._failures: dict[str, deque[datetime]] = {}

    def _prune(self, email: str, now: datetime) -> deque[datetime]:
        window_start = now - WINDOW
        attempts = self._failures.get(email)
        if attempts is None:
            return deque()
        # Filter every stale entry (timestamps may be injected out of order in tests).
        attempts = deque(attempt for attempt in attempts if attempt > window_start)
        if attempts:
            self._failures[email] = attempts
        else:
            del self._failures[email]
        return attempts

    def is_throttled(self, email: str, now: datetime | None = None) -> bool:
        """True when this email has >= ``MAX_FAILURES`` failures inside the window."""
        now = now or datetime.now(UTC)
        return len(self._prune(email, now)) >= MAX_FAILURES

    def record_failure(self, email: str, at: datetime | None = None) -> None:
        """Record one failed login attempt for ``email`` (``at`` is injectable for tests)."""
        at = at or datetime.now(UTC)
        attempts = self._prune(email, at)
        attempts.append(at)
        self._failures[email] = attempts

    def reset(self) -> None:
        """Forget all counters (used by tests)."""
        self._failures.clear()


#: Process-wide instance used by the login route.
login_throttle = LoginThrottle()
