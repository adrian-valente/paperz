"""Cache keys for the LLM layer (design §12: results are keyed by ``(task, model, prompt_version,
input_hash)``).

The chat key is the sha256 of the canonical JSON of task, model, prompt version, the messages and
the output model's JSON schema — so a prompt edit (different messages or version), a model change,
or an output-schema change all miss the cache. Embeddings are cached per text: sha256 of the
model plus the text. Keys are pure hashes, so they never contain the API key or prompt content
(design §13.1).
"""

import hashlib
import json
from collections.abc import Awaitable, Sequence
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmMessage, LlmUsage

__all__ = ["ContextualLlmCacheRepo", "chat_cache_key", "embed_cache_key"]


@runtime_checkable
class ContextualLlmCacheRepo(Protocol):
    """Optional extension of the frozen ``LlmCacheRepo`` for Postgres-backed repos whose table
    also stores ``task`` / ``model`` / ``prompt_version`` (``llm_cache`` has NOT NULL columns for
    them, which the frozen ``set(key, output, usage)`` signature cannot carry). The client calls
    :meth:`set_with_context` when the repo provides it and falls back to ``set`` otherwise."""

    def set_with_context(
        self,
        *,
        key: str,
        task: LlmTask,
        model: str,
        prompt_version: str,
        output: dict[str, object],
        usage: LlmUsage,
    ) -> Awaitable[None]: ...


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def chat_cache_key(
    *,
    task: LlmTask,
    model: str,
    prompt_version: str,
    messages: Sequence[LlmMessage],
    output_model: type[BaseModel],
) -> str:
    """sha256 over ``{task, model, prompt_version, messages, output_schema}`` (canonical JSON)."""
    payload = {
        "task": str(task),
        "model": model,
        "prompt_version": prompt_version,
        "messages": [dict(message) for message in messages],
        "output_schema": output_model.model_json_schema(),
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()


def embed_cache_key(*, model: str, text: str) -> str:
    """sha256 over ``{model, text}`` — one cache entry per embedded text."""
    return hashlib.sha256(_canonical({"model": model, "text": text})).hexdigest()
