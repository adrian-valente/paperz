"""The MCP rate limit, the retry hint and the allowed-origins/settings parsing (lane C5), unit
tests with a fake clock — no database.

The production limiter is 120 tool calls per minute per user; the tests drive the same
:class:`RateLimiter` with that capacity and check the burst cap, the continuous refill, the retry
hint and the per-user isolation. The settings tests cover ``PAPERZ_MCP_ALLOWED_HOSTS`` parsing:
an empty value means the default, and a comma-separated or JSON list is accepted.
"""

import pytest

from paperz.core.settings import DEFAULT_MCP_ALLOWED_HOSTS, Settings
from paperz.mcp import rate_limit as rate_limit_module
from paperz.mcp.rate_limit import MCP_RATE_LIMIT_PER_MINUTE, RateLimiter
from paperz.mcp.server import allowed_origins_for, retry_hint


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_burst_up_to_the_cap_then_denied_with_retry_hint() -> None:
    clock = FakeClock()
    limiter = RateLimiter(MCP_RATE_LIMIT_PER_MINUTE, 60.0, now=clock)
    for _ in range(MCP_RATE_LIMIT_PER_MINUTE):
        assert limiter.check("u1") is None, "the whole burst fits the bucket"
    wait = limiter.check("u1")
    assert wait is not None and wait > 0
    # 120 calls/minute refill at 2 tokens per second: the next token is half a second away.
    assert wait == pytest.approx(0.5, abs=1e-6)


def test_bucket_refills_continuously_and_caps_at_capacity() -> None:
    clock = FakeClock()
    limiter = RateLimiter(MCP_RATE_LIMIT_PER_MINUTE, 60.0, now=clock)
    for _ in range(MCP_RATE_LIMIT_PER_MINUTE):
        assert limiter.check("u1") is None
    clock.advance(30.0)  # half a minute: 60 tokens refilled
    for _ in range(60):
        assert limiter.check("u1") is None
    assert limiter.check("u1") is not None
    clock.advance(600.0)  # long idle: the bucket caps at the capacity, no over-accrual
    assert limiter.tokens_left("u1") == MCP_RATE_LIMIT_PER_MINUTE
    for _ in range(MCP_RATE_LIMIT_PER_MINUTE):
        assert limiter.check("u1") is None
    assert limiter.check("u1") is not None


def test_full_minute_restores_the_whole_budget() -> None:
    clock = FakeClock()
    limiter = RateLimiter(MCP_RATE_LIMIT_PER_MINUTE, 60.0, now=clock)
    for _ in range(MCP_RATE_LIMIT_PER_MINUTE):
        limiter.check("u1")
    assert limiter.check("u1") is not None
    clock.advance(60.0)
    for _ in range(MCP_RATE_LIMIT_PER_MINUTE):
        assert limiter.check("u1") is None
    assert limiter.check("u1") is not None


def test_buckets_are_per_key() -> None:
    clock = FakeClock()
    limiter = RateLimiter(2, 60.0, now=clock)
    assert limiter.check("alice") is None
    assert limiter.check("alice") is None
    assert limiter.check("alice") is not None, "alice's bucket is empty"
    assert limiter.check("bob") is None, "bob has his own bucket"
    clock.advance(30.0)
    assert limiter.check("alice") is None, "alice's bucket refilled independently"


def test_invalid_configuration_rejected() -> None:
    with pytest.raises(ValueError):
        RateLimiter(0, 60.0)
    with pytest.raises(ValueError):
        RateLimiter(10, 0.0)


def test_prune_runs_on_any_call_once_the_map_is_large(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N6: stale buckets are pruned on any call once the map grows past the threshold, not only on
    a refusal."""
    monkeypatch.setattr(rate_limit_module, "_PRUNE_ABOVE", 4)
    clock = FakeClock()
    limiter = RateLimiter(1, 60.0, now=clock)
    for i in range(5):  # all allowed: five full buckets, map above the threshold
        assert limiter.check(f"u{i}") is None
    assert len(limiter._buckets) == 5
    clock.advance(600.0)  # every bucket has refilled to full: all stale
    assert limiter.check("u5") is None
    assert len(limiter._buckets) == 1, "the stale buckets were pruned by the allowed call"


# --- retry hint (S2) ------------------------------------------------------------------------


def test_retry_hint_rounds_up_and_never_says_zero_seconds() -> None:
    """At 120 calls per minute the next token is at most 0.5 s away; the hint must still say a
    whole, positive number of seconds."""
    clock = FakeClock()
    limiter = RateLimiter(MCP_RATE_LIMIT_PER_MINUTE, 60.0, now=clock)
    for _ in range(MCP_RATE_LIMIT_PER_MINUTE):
        assert limiter.check("u1") is None
    retry_after = limiter.check("u1")
    assert retry_after is not None and retry_after == pytest.approx(0.5, abs=1e-6)
    assert retry_hint(retry_after) == "Retry in 1s, or slow down."
    assert retry_hint(12.3) == "Retry in 13s, or slow down."
    assert retry_hint(0.01) == "Retry in 1s, or slow down."


# --- allowed origins (N4) --------------------------------------------------------------------


def test_default_allowed_hosts_cover_bare_hosts_and_any_port() -> None:
    assert DEFAULT_MCP_ALLOWED_HOSTS == [
        "localhost:*",
        "localhost",
        "127.0.0.1:*",
        "127.0.0.1",
        "[::1]:*",
        "[::1]",
    ]
    settings = Settings(env="test")
    assert settings.mcp_allowed_hosts == DEFAULT_MCP_ALLOWED_HOSTS


def test_allowed_origins_cover_http_and_https_of_each_allowed_host() -> None:
    assert allowed_origins_for(["localhost:*", "127.0.0.1:*", "[::1]:*"]) == [
        "http://localhost:*",
        "https://localhost:*",
        "http://127.0.0.1:*",
        "https://127.0.0.1:*",
        "http://[::1]:*",
        "https://[::1]:*",
    ]
    # an exact host (no port wildcard) also allows the same host on any port
    assert allowed_origins_for(["paperz.example.com"]) == [
        "http://paperz.example.com",
        "https://paperz.example.com",
        "http://paperz.example.com:*",
        "https://paperz.example.com:*",
    ]
    # the default's bare hosts add their port-less origins, without duplicates
    origins = allowed_origins_for(DEFAULT_MCP_ALLOWED_HOSTS)
    assert len(origins) == len(set(origins))
    assert "http://localhost" in origins and "http://localhost:*" in origins
    assert "http://[::1]" in origins and "http://[::1]:*" in origins


# --- PAPERZ_MCP_ALLOWED_HOSTS parsing (B1) ---------------------------------------------------


def test_mcp_allowed_hosts_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERZ_MCP_ALLOWED_HOSTS", raising=False)
    assert Settings(env="test").mcp_allowed_hosts == DEFAULT_MCP_ALLOWED_HOSTS

    monkeypatch.setenv("PAPERZ_MCP_ALLOWED_HOSTS", "")
    assert Settings(env="test").mcp_allowed_hosts == DEFAULT_MCP_ALLOWED_HOSTS, (
        "an empty value means the default, it does not fail to parse"
    )

    monkeypatch.setenv("PAPERZ_MCP_ALLOWED_HOSTS", "paperz.example.com, localhost:*")
    assert Settings(env="test").mcp_allowed_hosts == ["paperz.example.com", "localhost:*"]

    monkeypatch.setenv("PAPERZ_MCP_ALLOWED_HOSTS", "paperz.example.com")
    assert Settings(env="test").mcp_allowed_hosts == ["paperz.example.com"]

    monkeypatch.setenv("PAPERZ_MCP_ALLOWED_HOSTS", '["paperz.example.com", "localhost:*"]')
    assert Settings(env="test").mcp_allowed_hosts == ["paperz.example.com", "localhost:*"]

    # an empty result is the default too, not an empty host list (which would 421 everything)
    for empty in ("[]", ",", " , "):
        monkeypatch.setenv("PAPERZ_MCP_ALLOWED_HOSTS", empty)
        assert Settings(env="test").mcp_allowed_hosts == DEFAULT_MCP_ALLOWED_HOSTS, empty
