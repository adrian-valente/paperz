"""Password hashing and policy (design §13: "Local accounts store passwords as argon2id
hashes").

``argon2-cffi``'s ``PasswordHasher`` is pinned to ``Type.ID`` (argon2id) with its default
parameters (t=3, m=64 MiB, p=4), and its ``verify`` compares the re-encoded hash with
``hmac.compare_digest`` internally, so verification is constant-time. Malformed hashes are
rejected the same way as wrong passwords, so ``verify_password`` never raises for bad input.
"""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type

#: Minimum password length, enforced by the API schemas and mirrored by the frontend
#: (``frontend/src/lib/password.ts`` ``MIN_PASSWORD_LENGTH``).
MIN_PASSWORD_LENGTH = 12

#: Upper bound so a huge password cannot be used to slow down hashing (argon2 itself allows
#: far more; this is a sanity cap, not a security boundary).
MAX_PASSWORD_LENGTH = 1024

_hasher = PasswordHasher(type=Type.ID)


def hash_password(password: str) -> str:
    """Hash a plaintext password with argon2id; returns the encoded hash string."""
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time check of ``password`` against an argon2id ``password_hash``.

    Returns ``False`` for a wrong password and for a malformed/unknown hash alike.
    """
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """True when the hash uses parameters other than the current policy (for future upgrades)."""
    try:
        return _hasher.check_needs_rehash(password_hash)
    except (VerificationError, InvalidHashError):
        return False
