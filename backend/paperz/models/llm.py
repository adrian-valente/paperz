"""LLM ops tables (design §4.6 ``prompt_templates`` / ``llm_usage``, §12 LLM layer).

Created by T14 (migration 0007). Producers: T16 (the LiteLLM ``LlmClient`` writes ``llm_cache``
and ``llm_usage``, loads the active ``prompt_templates`` row), T17 (seeds the default prompt
templates with migration 0008), T22 (admin edits create new template versions). Consumers: T21a/
T21b (analysis), T22 (usage dashboard, cost estimates), T25 (admin UI).

- ``prompt_templates`` is versioned per ``(task, version)`` with at most one active row per task
  (partial unique index); the active row's version is part of every LLM cache key and of the
  ``prompt_version`` stored on output rows.
- ``llm_cache`` maps the cache key — a hash of ``(task, model, prompt_version, input_hash)`` —
  to the validated output. Cache rows are immutable, so they carry only ``created_at``.
- ``llm_usage`` records every call, cache hits included (``cached = true``, zero tokens): task,
  model, tokens, cost, and the paper it belongs to when there is one. ``label_id`` has no FK yet
  (sprint 3 adds labels; the column is reserved).
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import LlmTask
from paperz.models import Base
from paperz.models.enums import llm_task


class PromptTemplate(Base):
    """design §4.6/§12 ``prompt_templates``: a versioned, admin-editable prompt for one LLM task.

    ``system`` and ``user`` are Jinja2 templates rendered with the task's variables (taxonomy
    rows, paper text, ...). Unique per ``(task, version)``; at most one active row per task
    (partial unique index). Editing a template inserts a new version and deactivates the old
    one; T22 then marks dependent outputs stale.
    """

    __tablename__ = "prompt_templates"
    __table_args__ = (
        Index("uq_prompt_templates_task_version", "task", "version", unique=True),
        Index(
            "uq_prompt_templates_active_task", "task", unique=True, postgresql_where=text("active")
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    task: Mapped[LlmTask] = mapped_column(llm_task)
    version: Mapped[int] = mapped_column(Integer)
    system: Mapped[str] = mapped_column(Text)
    user: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LlmCache(Base):
    """design §12 ``llm_cache``: validated LLM outputs keyed by ``key`` = hash of
    ``(task, model, prompt_version, input_hash)`` (T16 builds it; secrets never enter the key).

    A hit returns ``output`` without calling the provider (recorded in ``llm_usage`` with
    ``cached = true``). ``prompt_version`` is the composite version string from the
    ``contracts.llm.LlmClient`` protocol (template + taxonomy versions).
    """

    __tablename__ = "llm_cache"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    task: Mapped[LlmTask] = mapped_column(llm_task)
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmUsage(Base):
    """design §4.6 ``llm_usage``: one row per LLM call (cache hits included, ``cached = true``).

    Feeds the admin usage dashboard (by task, model, day) and T22's cost estimates.
    ``paper_id`` is ``SET NULL`` on paper deletion; ``label_id`` is reserved for sprint-3
    labelling and deliberately has no FK yet.
    """

    __tablename__ = "llm_usage"
    __table_args__ = (
        Index("ix_llm_usage_created_at", "created_at"),
        Index("ix_llm_usage_task_created_at", "task", "created_at"),
        Index("ix_llm_usage_paper_id", "paper_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    task: Mapped[LlmTask] = mapped_column(llm_task)
    model: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    cached: Mapped[bool] = mapped_column(Boolean, server_default="false")
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    label_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
