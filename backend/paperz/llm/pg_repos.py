"""Postgres implementations of the LLM storage contracts (design §4.6/§12; T14's models in
``paperz.models.llm``).

Like :mod:`paperz.core.source_repos`, every repo takes an ``async_sessionmaker`` and runs **its
own short transaction per call** (``sessionmaker.begin()``) — the LLM client is long-lived in the
worker and must never join a request's session. These are the production repos wired by
:func:`paperz.llm.client.build_llm_client`; tests of the client itself keep using the in-memory
fakes from ``paperz.contracts.fakes``.

- :class:`PgLlmCacheRepo` on ``llm_cache``. The frozen ``LlmCacheRepo.set(key, output, usage)``
  cannot carry the ``task``/``prompt_version`` that ``llm_cache`` stores as NOT NULL columns, so
  this repo also implements :class:`~paperz.llm.cache.ContextualLlmCacheRepo` and the client calls
  ``set_with_context`` when available (falling back to ``set`` for the in-memory fakes).
- :class:`PgUsageRecorder` on ``llm_usage``: one row per recorded call, cache hits included.
- :class:`PgPromptRepo` on ``prompt_templates``: the active row per task, as a
  ``contracts.llm.PromptTemplate``.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmUsage, PromptTemplate
from paperz.models.llm import LlmCache
from paperz.models.llm import LlmUsage as LlmUsageRow
from paperz.models.llm import PromptTemplate as PromptTemplateRow

__all__ = ["PgLlmCacheRepo", "PgPromptRepo", "PgUsageRecorder", "utcnow"]

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


def _cost_decimal(cost_usd: float | None) -> Decimal | None:
    return Decimal(str(cost_usd)) if cost_usd is not None else None


class PgLlmCacheRepo:
    """``LlmCacheRepo`` (+ :class:`ContextualLlmCacheRepo`) on the ``llm_cache`` table.

    ``get`` returns the stored ``output`` JSON (``None`` on a miss); ``set``/``set_with_context``
    upsert by primary key, so a rewritten entry replaces the old one atomically.
    """

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], *, clock: Clock = utcnow
    ) -> None:
        self._sessionmaker = sessionmaker
        self._clock = clock

    async def get(self, key: str) -> dict[str, Any] | None:
        async with self._sessionmaker.begin() as session:
            return (
                await session.execute(select(LlmCache.output).where(LlmCache.key == key))
            ).scalar_one_or_none()

    async def set(self, key: str, output: dict[str, object], usage: LlmUsage) -> None:
        """Frozen-contract ``set``: task/prompt_version are not available here, so they are
        stored as empty strings — prefer :meth:`set_with_context`, which the client uses when
        present."""
        await self.set_with_context(
            key=key,
            task=LlmTask.EMBED,
            model=usage.model,
            prompt_version="",
            output=output,
            usage=usage,
        )

    async def set_with_context(
        self,
        *,
        key: str,
        task: LlmTask,
        model: str,
        prompt_version: str,
        output: dict[str, object],
        usage: LlmUsage,
    ) -> None:
        stmt = (
            insert(LlmCache)
            .values(
                key=key,
                task=task,
                model=model,
                prompt_version=prompt_version,
                output=output,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=_cost_decimal(usage.cost_usd),
            )
            .on_conflict_do_update(
                index_elements=[LlmCache.key],
                set_={
                    "task": task,
                    "model": model,
                    "prompt_version": prompt_version,
                    "output": output,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cost_usd": _cost_decimal(usage.cost_usd),
                },
            )
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)


class PgUsageRecorder:
    """``UsageRecorder`` on the ``llm_usage`` table: one inserted row per recorded call (cache
    hits included, with ``cached = true`` and zero cost)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def record(
        self,
        *,
        task: LlmTask,
        usage: LlmUsage,
        paper_id: UUID | None = None,
        label_id: UUID | None = None,
    ) -> None:
        async with self._sessionmaker.begin() as session:
            session.add(
                LlmUsageRow(
                    task=task,
                    model=usage.model,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost_usd=_cost_decimal(usage.cost_usd),
                    cached=usage.cached,
                    paper_id=paper_id,
                    label_id=label_id,
                )
            )


class PgPromptRepo:
    """``PromptRepo`` on ``prompt_templates``: the active row for a task, returned as the frozen
    :class:`~paperz.contracts.llm.PromptTemplate` (``version`` included — it goes into every
    ``prompt_version``/cache key)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def active(self, task: LlmTask) -> PromptTemplate:
        async with self._sessionmaker.begin() as session:
            row = (
                await session.execute(
                    select(PromptTemplateRow).where(
                        PromptTemplateRow.task == task, PromptTemplateRow.active.is_(True)
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            raise LookupError(f"no active prompt template for task {task}")
        return PromptTemplate(task=row.task, version=row.version, system=row.system, user=row.user)
