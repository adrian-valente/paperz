"""Authentication and session primitives (design §13, task T2).

- ``passwords``: argon2id hashing and the password policy;
- ``secrets``: CSPRNG secret generation, SHA-256 storage hashes, constant-time comparison;
- ``sessions``: the ``user_sessions`` table accessors and the session/CSRF cookies;
- ``csrf``: the double-submit check on cookie-authenticated mutating requests;
- ``throttle``: the in-memory per-email login throttle;
- ``service``: account-level query helpers;
- ``deps``: the ``current_user`` / ``require_admin`` FastAPI dependencies used by every router.
"""
