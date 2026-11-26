"""Secret generation, hashing and comparison (design §13).

Rules implemented here:

- Session ids, invite tokens and API tokens are random URL-safe strings from the ``secrets``
  module (CSPRNG).
- Only SHA-256 digests of session ids, invite tokens and API tokens are stored in the database,
  so a DB leak does not leak usable credentials. Database lookups therefore compare digests,
  never raw secrets — the timing profile of a digest lookup does not depend on the secret.
- Every comparison of secrets that happens in Python (the CSRF double-submit check) goes through
  ``secure_compare`` (``hmac.compare_digest``), which is constant-time.
- API tokens carry a short non-secret label (their first characters) so the UI can show a
  recognizable ``prefix`` next to the token list; ``api_tokens.hash`` stores
  ``"<prefix>.<sha256>"`` — never the raw token, which is shown exactly once at creation.
"""

import hashlib
import hmac
import secrets

#: Length of the user-visible token prefix (e.g. ``"pz_Ab3dEf"``).
TOKEN_PREFIX_LENGTH = 8

#: Prefix of every issued API token, so tokens are recognizable in configs/logs-by-name only.
API_TOKEN_SCHEME = "pz_"


def new_secret(num_bytes: int = 32) -> str:
    """A fresh URL-safe random string (``num_bytes`` of entropy)."""
    return secrets.token_urlsafe(num_bytes)


def new_session_id() -> str:
    """Raw session id; only its SHA-256 digest is stored server-side."""
    return new_secret(32)


def new_invite_token() -> str:
    """Raw invite token, embedded in ``/invite/{token}`` links (32 chars). Only its SHA-256
    digest is stored in ``invites.token``; the raw value is returned once, by
    ``POST /auth/invites``."""
    return new_secret(24)


def new_api_token() -> str:
    """Raw personal API token, shown once; accepted as ``Authorization: Bearer``."""
    return API_TOKEN_SCHEME + new_secret(32)


def hash_secret(raw: str) -> str:
    """SHA-256 hex digest of a raw secret — this is what gets stored."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def secure_compare(a: str, b: str) -> bool:
    """Constant-time string comparison for secrets (``hmac.compare_digest``)."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def encode_api_token(raw: str) -> str:
    """The value stored in ``api_tokens.hash``: ``"<prefix>.<sha256(raw)>"``.

    The prefix is the first ``TOKEN_PREFIX_LENGTH`` characters of the raw token — a non-secret
    label (48 bits of a ~260-bit token) that lets the token list show a recognizable prefix. The
    raw token itself is never stored or recoverable.
    """
    return f"{raw[:TOKEN_PREFIX_LENGTH]}.{hash_secret(raw)}"


def stored_token_prefix(encoded_hash: str) -> str:
    """The UI prefix out of a stored ``api_tokens.hash`` value."""
    return encoded_hash.split(".", 1)[0]
