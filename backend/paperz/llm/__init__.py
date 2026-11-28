"""LLM layer (design §12; planning/2026-11-28-sprint-2.md T16).

One package, one provider for now (Mistral through LiteLLM):

- :class:`~paperz.llm.client.LiteLlmClient` implements the frozen
  :class:`~paperz.contracts.llm.LlmClient` protocol over ``litellm.acompletion`` /
  ``litellm.aembedding``: JSON-schema structured output with validation and one repair retry,
  429/5xx/timeout backoff with full jitter honouring ``Retry-After`` (then ``LlmUnavailable`` so
  the queue defers), 400/context-too-long as ``LlmError``, per-provider concurrency semaphore
  plus an in-process requests-per-second bucket, a ``(task, model, prompt_version, input_hash)``
  cache, usage/cost recording on every call (cache hits included), and API-key redaction.
- :class:`~paperz.llm.settings.DbSettingsReader` reads the model-per-task, limits and price
  overrides from the runtime ``settings`` table (``SettingKey.LLM_*``) through its own short
  transactions — the client is long-lived in the worker and must not hold a request session.
- :mod:`paperz.llm.prompts` renders ``prompt_templates`` rows with Jinja2 and builds the
  ``prompt_version`` string that goes into cache keys and stored outputs.
- :mod:`paperz.llm.cache` / :mod:`paperz.llm.cost` / :mod:`paperz.llm.throttle` /
  :mod:`paperz.llm.redaction` are the small pieces the client is built from.

LiteLLM process-wide configuration (verified against the installed litellm 1.111.0):

- ``LITELLM_LOCAL_MODEL_COST_MAP=True`` makes LiteLLM price every call from its bundled
  ``model_prices_and_context_window_backup.json`` and never fetch the price map at runtime.
- ``LITELLM_LOG=ERROR`` plus ``litellm.suppress_debug_info`` / ``litellm.turn_off_message_logging``
  keep request bodies out of the logs (PostHog telemetry only activates with ``POSTHOG_API_KEY``,
  which is never set here). ``litellm.num_retries = 0`` disables LiteLLM's own tenacity retries so
  there is exactly one retry policy (ours, in the client).
- ``litellm.disable_aiohttp_transport = True`` forces the httpx transport. LiteLLM 1.111 uses an
  aiohttp transport by default, which respx cannot intercept; with httpx, ``mistral/...`` calls go
  to ``POST {api_base}/chat/completions`` (and ``/embeddings``) through a plain
  ``httpx.AsyncClient``, so tests mock the provider with respx. ``api_base`` is normalised with
  ``ensure_api_route(base, "v1")``: an ``llm_api_base`` without a trailing ``/v1`` gets one
  appended, so both ``http://mock:8099/llm`` and ``http://mock:8099/llm/v1`` reach
  ``http://mock:8099/llm/v1/chat/completions`` — the OpenAI-compatible shape the E2E mock speaks.
- ``DEFAULT_MAX_RETRIES=0`` (env, read by litellm's constants at import): the mistral *embedding*
  path goes through an OpenAI-SDK client that litellm builds without forwarding ``num_retries``,
  so the SDK's own retry default (2 retries = 3 HTTP attempts per call) would otherwise multiply
  every embed attempt; with 0, one ``aembedding`` call costs exactly one HTTP request.
- ``response_format`` is passed through unchanged for ``mistral/...`` models
  (``MistralConfig`` copies it into the request body), and Mistral natively supports
  ``{"type": "json_schema", "json_schema": {"name", "schema", "strict"}}``; the bundled price map
  marks ``mistral/mistral-large-4`` as ``supports_response_schema``.

The Postgres repos for the cache, usage and prompt tables (``PgLlmCacheRepo``, ``PgUsageRecorder``,
``PgPromptRepo``) land once T14's tables merge; until then the client is wired with the contract
fakes (``paperz.contracts.fakes``).
"""

import os

# Must be set before litellm is imported anywhere: litellm reads these at import/call time.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_LOG", "ERROR")
# LiteLLM's mistral *embedding* branch does not forward `num_retries`/`max_retries` to the
# OpenAI-SDK client it builds for openai-compatible providers; the SDK then retries on its own
# (default 2 retries = 3 HTTP attempts per call). DEFAULT_MAX_RETRIES is the env knob litellm's
# constants read at import time for exactly those SDK clients; 0 provably yields one HTTP
# request per aembedding call (verified against litellm 1.111.0 with respx).
os.environ.setdefault("DEFAULT_MAX_RETRIES", "0")

import litellm

# One retry policy (ours), no telemetry, no request bodies in logs, httpx transport (see above).
litellm.num_retries = 0
litellm.suppress_debug_info = True
litellm.turn_off_message_logging = True
litellm.disable_aiohttp_transport = True

from paperz.llm.cache import ContextualLlmCacheRepo, chat_cache_key, embed_cache_key  # noqa: E402
from paperz.llm.client import LiteLlmClient, build_llm_client, create_llm_client  # noqa: E402
from paperz.llm.cost import cost_usd  # noqa: E402
from paperz.llm.pg_repos import PgLlmCacheRepo, PgPromptRepo, PgUsageRecorder  # noqa: E402
from paperz.llm.prompts import load_and_render, prompt_version, render_prompt  # noqa: E402
from paperz.llm.redaction import (  # noqa: E402
    RedactSecretsLogFilter,
    SecretScrubber,
    install_log_redaction,
    scrub_exception,
)
from paperz.llm.settings import (  # noqa: E402
    DEFAULT_EMBED_BATCH_SIZE,
    DEFAULT_MAX_PARALLEL,
    DEFAULT_REQUESTS_PER_S,
    DbSettingsReader,
    LlmRuntimeSettings,
    ModelPrice,
    SettingsReader,
)
from paperz.llm.throttle import LlmThrottle, ParallelGate, TokenBucket  # noqa: E402

__all__ = [
    "DEFAULT_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_PARALLEL",
    "DEFAULT_REQUESTS_PER_S",
    "ContextualLlmCacheRepo",
    "DbSettingsReader",
    "LiteLlmClient",
    "LlmRuntimeSettings",
    "LlmThrottle",
    "ModelPrice",
    "ParallelGate",
    "PgLlmCacheRepo",
    "PgPromptRepo",
    "PgUsageRecorder",
    "RedactSecretsLogFilter",
    "SecretScrubber",
    "SettingsReader",
    "TokenBucket",
    "build_llm_client",
    "chat_cache_key",
    "cost_usd",
    "create_llm_client",
    "embed_cache_key",
    "install_log_redaction",
    "load_and_render",
    "prompt_version",
    "render_prompt",
    "scrub_exception",
]
