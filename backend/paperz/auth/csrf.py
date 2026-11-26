"""CSRF protection for cookie-authenticated mutating requests (design §13).

Double-submit cookie: the API sets a readable ``csrftoken`` cookie; every mutating request
(POST/PUT/PATCH/DELETE) that is authenticated by the **session cookie** must echo that value in
the ``X-CSRF-Token`` header. Requests authenticated with ``Authorization: Bearer`` (API tokens)
are exempt — they are not ambient-credential requests, so CSRF does not apply.

The comparison uses ``hmac.compare_digest`` (constant-time). Public endpoints (login, setup,
signup, invite info) are not session-authenticated and therefore not CSRF-checked; the browser
cannot be tricked into revealing anything there beyond the credentials the attacker already has.
"""

from fastapi import HTTPException, Request, status

from paperz.auth.secrets import secure_compare
from paperz.auth.sessions import CSRF_COOKIE_NAME, CSRF_HEADER_NAME

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_mutating(method: str) -> bool:
    """True for methods that must carry the CSRF header (mirrors the frontend helper)."""
    return method.upper() not in SAFE_METHODS


def enforce_csrf(request: Request) -> None:
    """Raise 403 unless the ``X-CSRF-Token`` header matches the ``csrftoken`` cookie."""
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if (
        cookie_token is None
        or header_token is None
        or not secure_compare(cookie_token, header_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF token missing or invalid",
        )
