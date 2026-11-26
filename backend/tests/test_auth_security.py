"""Unit tests for T2's auth primitives that need no database: argon2id password hashing, secret
generation/hashing/comparison, API-token encoding, and the in-memory login throttle."""

import string
from datetime import UTC, datetime, timedelta

from paperz.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    hash_password,
    needs_rehash,
    verify_password,
)
from paperz.auth.secrets import (
    TOKEN_PREFIX_LENGTH,
    encode_api_token,
    hash_secret,
    new_api_token,
    new_invite_token,
    new_secret,
    new_session_id,
    secure_compare,
    stored_token_prefix,
)
from paperz.auth.throttle import MAX_FAILURES, WINDOW, LoginThrottle

PASSWORD = "correct horse battery staple"


def test_password_hash_is_argon2id() -> None:
    assert hash_password(PASSWORD).startswith("$argon2id$")


def test_verify_password_roundtrip() -> None:
    password_hash = hash_password(PASSWORD)
    assert verify_password(PASSWORD, password_hash) is True
    assert verify_password("wrong password", password_hash) is False
    assert needs_rehash(password_hash) is False


def test_verify_password_rejects_malformed_hash_without_raising() -> None:
    assert verify_password(PASSWORD, "not-a-hash") is False
    assert verify_password(PASSWORD, "$argon2id$v=19$m=1,t=1,p=1$xx$yy") is False


def test_password_hashes_use_a_random_salt() -> None:
    assert hash_password(PASSWORD) != hash_password(PASSWORD)


def test_password_policy_constants() -> None:
    assert MIN_PASSWORD_LENGTH == 12  # mirrors frontend/src/lib/password.ts
    assert MAX_PASSWORD_LENGTH >= MIN_PASSWORD_LENGTH


def test_hash_secret_is_a_sha256_hex_digest() -> None:
    digest = hash_secret("some raw secret")
    assert len(digest) == 64
    assert digest == hash_secret("some raw secret")
    assert digest != hash_secret("another secret")


def test_secure_compare_is_exact_and_length_safe() -> None:
    assert secure_compare("abc", "abc") is True
    assert secure_compare("abc", "abd") is False
    assert secure_compare("abc", "abcd") is False
    assert secure_compare("", "") is True


def test_new_secrets_are_unique_urlsafe_strings() -> None:
    secrets = {new_secret() for _ in range(100)}
    assert len(secrets) == 100
    urlsafe = set(string.ascii_letters + string.digits + "-_")
    assert all(set(s) <= urlsafe for s in secrets)
    assert len(new_session_id()) > 32
    assert len(new_invite_token()) == 32


def test_api_token_scheme_and_encoding_roundtrip() -> None:
    raw = new_api_token()
    assert raw.startswith("pz_")
    encoded = encode_api_token(raw)
    prefix, digest = encoded.split(".", 1)
    assert prefix == raw[:TOKEN_PREFIX_LENGTH]
    assert digest == hash_secret(raw)
    assert stored_token_prefix(encoded) == prefix
    # The raw token is not recoverable from the stored value.
    assert raw not in encoded


def test_throttle_blocks_after_max_failures_within_window() -> None:
    throttle = LoginThrottle()
    email = "user@example.org"
    assert throttle.is_throttled(email) is False
    now = datetime.now(UTC)
    for i in range(MAX_FAILURES):
        throttle.record_failure(email, at=now - timedelta(seconds=i))
    assert throttle.is_throttled(email, now=now) is True
    # A different email is unaffected.
    assert throttle.is_throttled("other@example.org", now=now) is False


def test_throttle_window_expires() -> None:
    throttle = LoginThrottle()
    email = "user@example.org"
    long_ago = datetime.now(UTC) - WINDOW - timedelta(seconds=1)
    for _ in range(MAX_FAILURES):
        throttle.record_failure(email, at=long_ago)
    assert throttle.is_throttled(email) is False


def test_throttle_counts_only_recent_failures() -> None:
    throttle = LoginThrottle()
    email = "user@example.org"
    now = datetime.now(UTC)
    for _ in range(MAX_FAILURES - 1):
        throttle.record_failure(email, at=now)
    throttle.record_failure(email, at=now - WINDOW - timedelta(seconds=1))
    assert throttle.is_throttled(email, now=now) is False


def test_throttle_reset() -> None:
    throttle = LoginThrottle()
    for _ in range(MAX_FAILURES):
        throttle.record_failure("user@example.org")
    assert throttle.is_throttled("user@example.org") is True
    throttle.reset()
    assert throttle.is_throttled("user@example.org") is False
