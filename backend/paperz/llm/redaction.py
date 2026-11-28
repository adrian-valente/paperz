"""API-key redaction (design §13.1: the Mistral key never reaches logs, errors or cache keys).

:class:`SecretScrubber` replaces every known secret with ``[redacted]`` in a string.
:func:`scrub_exception` does the same for an exception **in place** — args and litellm's
``message`` attribute, walking the whole ``__cause__``/``__context__`` chain — so a raised error
whose chain carries a raw provider exception (a 401 body echoing the key) cannot leak it through
``traceback.format_exception``. :class:`RedactSecretsLogFilter` applies the same to log records,
including ``record.exc_info`` tracebacks, and :func:`install_log_redaction` attaches it to the
named loggers **and to the root logger's handlers** — logger-level filters never run for records
emitted by child loggers (``paperz.llm.client``, ...) that propagate to the root handlers, so the
handler-level filter is the one that actually covers them. Cache keys are pure sha256 hashes (see
:mod:`paperz.llm.cache`), so they cannot contain the key by construction.
"""

import logging
from collections.abc import Iterable

__all__ = [
    "RedactSecretsLogFilter",
    "SecretScrubber",
    "install_log_redaction",
    "scrub_exception",
]

REDACTED = "[redacted]"

#: Loggers litellm/paperz actually emit to. LiteLLM's logger is named ``LiteLLM`` (capital) —
#: see ``litellm/_logging.py``.
DEFAULT_LOGGER_NAMES = ("litellm", "LiteLLM", "paperz")


class SecretScrubber:
    """Replaces each known secret with ``[redacted]`` in arbitrary text."""

    def __init__(self, secrets: Iterable[str | None] = ()) -> None:
        self._secrets: list[str] = []
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str | None) -> None:
        if secret and secret not in self._secrets:
            self._secrets.append(secret)

    @property
    def secrets(self) -> tuple[str, ...]:
        return tuple(self._secrets)

    def scrub(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, REDACTED)
        return text


def scrub_exception(exc: BaseException, scrubber: SecretScrubber) -> BaseException:
    """Scrub ``exc`` and its whole cause/context chain **in place** (args and litellm's
    ``message`` attribute), so tracebacks rendered from it cannot contain a secret. Returns
    ``exc`` for convenient chaining (``raise LlmError(...) from scrub_exception(exc, s)``)."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        try:
            current.args = tuple(
                scrubber.scrub(arg) if isinstance(arg, str) else arg for arg in current.args
            )
            message = getattr(current, "message", None)
            if isinstance(message, str):
                current.message = scrubber.scrub(message)  # type: ignore[attr-defined]
        except Exception:
            pass
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)
    return exc


class RedactSecretsLogFilter(logging.Filter):
    """A ``logging.Filter`` that scrubs secrets from every record before it is formatted —
    the message (and its args) *and* the ``exc_info`` traceback text."""

    def __init__(self, scrubber: SecretScrubber) -> None:
        super().__init__()
        self._scrubber = scrubber

    def filter(self, record: logging.LogRecord) -> bool:
        # Format now (args may hold the secret) and drop the args so nothing re-formats them later.
        record.msg = self._scrubber.scrub(record.getMessage())
        record.args = None
        # ``exc_info`` is a tuple when set, but a plain bool when the caller passed exc_info=False.
        exc_info = record.exc_info
        if isinstance(exc_info, tuple) and len(exc_info) == 3 and exc_info[1] is not None:
            scrub_exception(exc_info[1], self._scrubber)
        return True


#: One process-wide scrubber that accumulates every secret ever installed, so all filters
#: (attached at different times, e.g. per test) redact every known key.
_GLOBAL_SCRUBBER = SecretScrubber()


def install_log_redaction(
    secrets: Iterable[str | None], logger_names: Iterable[str] = DEFAULT_LOGGER_NAMES
) -> SecretScrubber:
    """Install redaction on the named loggers **and on every handler of the root logger** (the
    handler-level filter is what scrubs records from child loggers like ``paperz.llm.client``
    that propagate to the root handlers). Idempotent per logger/handler; returns the shared
    scrubber with the new secrets added."""
    for secret in secrets:
        _GLOBAL_SCRUBBER.add(secret)
    log_filter = RedactSecretsLogFilter(_GLOBAL_SCRUBBER)
    for name in logger_names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactSecretsLogFilter) for f in logger.filters):
            logger.addFilter(log_filter)
    root = logging.getLogger()
    for handler in list(root.handlers):
        if not any(isinstance(f, RedactSecretsLogFilter) for f in handler.filters):
            handler.addFilter(log_filter)
    return _GLOBAL_SCRUBBER
