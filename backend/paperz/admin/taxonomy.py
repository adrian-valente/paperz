"""Taxonomy and prompt versioning (design §4.3, §4.4, §12; T22).

Versioning rule: taxonomies and prompt templates are **never edited in place**. ``PUT`` inserts
``version + 1`` of the key/task, copying the fields the request leaves unspecified from the
currently active row (a new key starts at version 1 with the submitted fields only), and makes
the new version active in the same transaction — the partial unique indexes
(``uq_*_active_*``) allow at most one active row per key, so deactivating the old row and
activating the new one is atomic. ``activate`` switches the active row to any existing version
(e.g. rolling back). Both paths then re-mark stale outputs
(:func:`paperz.admin.staleness.remark_stale`).

All functions run in the caller's transaction; the routes commit.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.staleness import remark_stale
from paperz.contracts.domain import LlmTask
from paperz.models.analysis import CitationType, PaperType
from paperz.models.llm import PromptTemplate
from paperz.schemas.admin import CitationTypeUpdate, PaperTypeUpdate


class UnknownKey(LookupError):
    """No row exists for the requested key/task+version (the API maps it to 404)."""


async def _latest(session: AsyncSession, model: Any, key: str) -> Any:
    """The active row of ``key`` when present, else the highest-version row (fields are copied
    from it on save), else ``None``."""
    row = (
        await session.execute(
            select(model)
            .where(model.key == key, model.active.is_(True))
            .order_by(model.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        return row
    return (
        await session.execute(
            select(model).where(model.key == key).order_by(model.version.desc()).limit(1)
        )
    ).scalar_one_or_none()


def _key_column(model: Any) -> Any:
    """The taxonomy key column: ``key`` for taxonomy rows, ``task`` for prompt templates."""
    return model.key if hasattr(model, "key") else model.task


async def _max_version(session: AsyncSession, model: Any, key: str | LlmTask) -> int:
    value = (
        await session.execute(
            select(model.version)
            .where(_key_column(model) == key)
            .order_by(model.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return 0 if value is None else int(value)


async def _switch_active(
    session: AsyncSession, model: Any, key: str | LlmTask, version: int
) -> Any:
    """Deactivate every row of the key and activate ``(key, version)`` — atomically, thanks to
    the partial unique index (the API maps a missing version to 404 before calling this)."""
    key_col = _key_column(model)
    await session.execute(model.__table__.update().where(key_col == key).values(active=False))
    target = (
        await session.execute(select(model).where(key_col == key, model.version == version))
    ).scalar_one_or_none()
    if target is None:
        raise UnknownKey(f"no version {version} for {key}")
    target.active = True
    await session.flush()


# --------------------------------------------------------------------------- paper types
# ---------------------------------------------------------------------------


async def upsert_paper_type(session: AsyncSession, key: str, body: PaperTypeUpdate) -> PaperType:
    """Create ``version + 1`` of paper type ``key`` (version 1 for a new key), copying
    unspecified fields from the previously active row, activate it, and re-mark stale outputs."""
    prev = await _latest(session, PaperType, key)
    new_version = (await _max_version(session, PaperType, key)) + 1
    row = PaperType(
        key=key,
        name=body.name if body.name is not None else (prev.name if prev else key),
        description=body.description
        if body.description is not None
        else (prev.description if prev else None),
        summary_schema=body.summary_schema
        if body.summary_schema is not None
        else (prev.summary_schema if prev else None),
        summary_instructions=body.summary_instructions
        if body.summary_instructions is not None
        else (prev.summary_instructions if prev else None),
        secondary_fields=body.secondary_fields
        if body.secondary_fields is not None
        else (prev.secondary_fields if prev else []),
        active=False,
        version=new_version,
    )
    session.add(row)
    await session.flush()
    await _switch_active(session, PaperType, key, new_version)
    await remark_stale(session)
    return row


async def activate_paper_type(session: AsyncSession, key: str, version: int) -> PaperType:
    """Make ``version`` the active version of paper type ``key``; re-mark stale outputs."""
    await _switch_active(session, PaperType, key, version)
    await remark_stale(session)
    return (
        await session.execute(
            select(PaperType).where(PaperType.key == key, PaperType.version == version)
        )
    ).scalar_one()


async def list_paper_types(session: AsyncSession) -> list[PaperType]:
    """The active version of every paper type, ordered by key."""
    rows = (
        (
            await session.execute(
                select(PaperType).where(PaperType.active.is_(True)).order_by(PaperType.key)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_paper_type(session: AsyncSession, key: str, version: int) -> PaperType:
    row = (
        await session.execute(
            select(PaperType).where(PaperType.key == key, PaperType.version == version)
        )
    ).scalar_one_or_none()
    if row is None:
        raise UnknownKey(f"no paper type {key} version {version}")
    return row


# --------------------------------------------------------------------------- citation types
# ---------------------------------------------------------------------------


async def upsert_citation_type(
    session: AsyncSession, key: str, body: CitationTypeUpdate
) -> CitationType:
    """Create ``version + 1`` of citation type ``key``, activate it, re-mark stale outputs."""
    prev = await _latest(session, CitationType, key)
    new_version = (await _max_version(session, CitationType, key)) + 1
    row = CitationType(
        key=key,
        name=body.name if body.name is not None else (prev.name if prev else key),
        description=body.description
        if body.description is not None
        else (prev.description if prev else None),
        prompt_hint=body.prompt_hint
        if body.prompt_hint is not None
        else (prev.prompt_hint if prev else None),
        active=False,
        version=new_version,
    )
    session.add(row)
    await session.flush()
    await _switch_active(session, CitationType, key, new_version)
    await remark_stale(session)
    return row


async def activate_citation_type(session: AsyncSession, key: str, version: int) -> CitationType:
    """Make ``version`` the active version of citation type ``key``; re-mark stale outputs."""
    await _switch_active(session, CitationType, key, version)
    await remark_stale(session)
    return (
        await session.execute(
            select(CitationType).where(CitationType.key == key, CitationType.version == version)
        )
    ).scalar_one()


async def list_citation_types(session: AsyncSession) -> list[CitationType]:
    """The active version of every citation type, ordered by key."""
    rows = (
        (
            await session.execute(
                select(CitationType).where(CitationType.active.is_(True)).order_by(CitationType.key)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


# --------------------------------------------------------------------------- prompt templates
# ---------------------------------------------------------------------------


async def upsert_prompt(
    session: AsyncSession, task: LlmTask, system: str, user: str, *, by: UUID | None
) -> PromptTemplate:
    """Create ``version + 1`` of the task's template (version 1 when the task has none), make it
    active, and re-mark stale outputs."""
    prev_version = await _max_version(session, PromptTemplate, task)
    row = PromptTemplate(
        task=task,
        version=prev_version + 1,
        system=system,
        user=user,
        active=False,
        created_by=by,
    )
    session.add(row)
    await session.flush()
    await _switch_active(session, PromptTemplate, task, row.version)
    await remark_stale(session)
    return row


async def activate_prompt(session: AsyncSession, task: LlmTask, version: int) -> PromptTemplate:
    """Make ``version`` the active version of the task's template; re-mark stale outputs."""
    await _switch_active(session, PromptTemplate, task, version)
    await remark_stale(session)
    return (
        await session.execute(
            select(PromptTemplate).where(
                PromptTemplate.task == task, PromptTemplate.version == version
            )
        )
    ).scalar_one()


async def list_prompts(session: AsyncSession) -> list[PromptTemplate]:
    """The active template of every task that has one, ordered by task."""
    rows = (
        (
            await session.execute(
                select(PromptTemplate)
                .where(PromptTemplate.active.is_(True))
                .order_by(PromptTemplate.task)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def list_prompt_versions(session: AsyncSession, task: LlmTask) -> list[PromptTemplate]:
    """All versions of one task's template, newest first."""
    rows = (
        (
            await session.execute(
                select(PromptTemplate)
                .where(PromptTemplate.task == task)
                .order_by(PromptTemplate.version.desc(), PromptTemplate.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)
