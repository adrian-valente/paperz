"""New-label dedup for the labelling sub-step (design §6.5c).

A proposed new label is first matched **exactly** (case/whitespace-insensitive) against the
pool's names and aliases. Otherwise its ``name + description`` is embedded and compared by cosine
similarity to the pool's label embeddings (lazily (re)embedded when NULL or produced by another
model — the labels service nulls the embedding on create/rename/describe):

- ``>= auto_merge`` (``settings['labels.dedup']``) → the existing label;
- ``>= ask_llm`` → a ``label_dedup`` call (two labels with name, description and up to three
  example paper titles each) decides; ``same = true`` → the existing label;
- below ``ask_llm`` → the label is **created** (``created_by = llm``, ``created_from_paper_id``,
  embedding stored); the sub-step publishes
  :class:`~paperz.contracts.events.LabelCreated` once the row exists.

Two workers may create the same name concurrently: :func:`create_label` inserts with
``ON CONFLICT DO NOTHING`` on the partial unique index (``(pool_id, lower(name)) WHERE
merged_into IS NULL``) and re-selects, so the loser reuses the winner's row.
"""

import math
from collections.abc import Sequence
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.labels import DEFAULT_LABELS_TOP_K, LabelCreatedBy, LabelDedupThresholds
from paperz.contracts.llm import LlmClient, PromptRepo
from paperz.llm.defaults.labels import (
    DEDUP_MAX_EXAMPLE_TITLES,
    DedupLabelView,
    LabelDedupInput,
    load_and_render_label_dedup,
)
from paperz.models.labels import Label, LabelAlias, LabelPool, PaperLabel
from paperz.models.ops import Setting
from paperz.models.papers import Paper
from paperz.schemas.llm_outputs_labels import LabelDedupOutput

__all__ = [
    "build_name_index",
    "cosine_similarity",
    "create_label",
    "ensure_label_embeddings",
    "example_titles_for_label",
    "label_embedding_text",
    "load_dedup_thresholds",
    "load_labels_top_k",
    "normalize_label_name",
    "resolve_label_name",
    "resolve_proposed_label",
]


def normalize_label_name(name: str) -> str:
    """A label name as stored: stripped, internal whitespace collapsed (the uniqueness index is
    on ``lower(name)``, so case is already insensitive)."""
    return " ".join(name.split())


def _name_key(name: str) -> str:
    """The case/whitespace-insensitive lookup key of a name or alias — ``str.lower()``, the same
    folding Postgres' ``lower()`` (the unique index is on ``lower(name)``) applies, so the
    in-memory keys and the SQL comparisons agree exactly."""
    return normalize_label_name(name).lower()


def build_name_index(
    labels: Sequence[Label], aliases: Sequence[LabelAlias]
) -> tuple[dict[str, Label], dict[UUID, Label]]:
    """The name-resolution tables of a pool: ``{normalized name/alias: label}`` over **all** the
    pool's labels (merged ones included — their names still resolve through the chain) and their
    aliases, plus ``{label_id: label}`` for following ``merged_into``.

    On a key collision a **non-merged** label always wins: a merge frees the merged label's name
    (the partial unique index covers only non-merged rows), so an active label may have reused
    it — that active label must own the key, never the merged one. Merged labels (and their
    aliases) only fill keys no active label claims."""
    by_id = {label.id: label for label in labels}
    index: dict[str, Label] = {}

    def put(name: str, label: Label) -> None:
        key = _name_key(name)
        existing = index.get(key)
        if existing is not None and existing.merged_into is None:
            return  # an active label already owns this key
        index[key] = label

    # Merged labels and their aliases first (lowest priority) ...
    for label in labels:
        if label.merged_into is not None:
            put(label.name, label)
    for alias in aliases:
        target = by_id.get(alias.label_id)
        if target is not None and target.merged_into is not None:
            put(alias.alias, target)
    # ... then the active labels and their aliases, which win collisions.
    for label in labels:
        if label.merged_into is None:
            put(label.name, label)
    for alias in aliases:
        target = by_id.get(alias.label_id)
        if target is not None and target.merged_into is None:
            put(alias.alias, target)
    return index, by_id


def resolve_label_name(
    name: str, name_index: dict[str, Label], by_id: dict[UUID, Label]
) -> Label | None:
    """Map an LLM-returned name to the surviving label: exact case/whitespace-insensitive match
    on names and aliases, then follow ``merged_into`` chains (cycle-safe) to the non-merged
    label. ``None`` when no name or alias of the pool matches — the caller then treats the name
    as a proposed new label (never silently dropped)."""
    label = name_index.get(_name_key(name))
    if label is None:
        return None
    seen: set[UUID] = set()
    while label.merged_into is not None and label.id not in seen:
        seen.add(label.id)
        target = by_id.get(label.merged_into)
        if target is None:
            break
        label = target
    return label


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two vectors (0.0 when either is empty or has zero norm)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def label_embedding_text(name: str, description: str | None) -> str:
    """The text a label is embedded from (``labels.embedding``): name + description."""
    return f"{name}\n{description or ''}"


async def load_dedup_thresholds(session: AsyncSession) -> LabelDedupThresholds:
    """``settings['labels.dedup']`` validated as :class:`LabelDedupThresholds`; the shipped
    defaults when the row is missing or invalid (a bad row must not break the worker)."""
    value = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.LABELS_DEDUP))
    ).scalar_one_or_none()
    if value is None:
        return LabelDedupThresholds()
    try:
        return LabelDedupThresholds.model_validate(value)
    except ValidationError:
        return LabelDedupThresholds()


async def load_labels_top_k(session: AsyncSession) -> int:
    """``settings['labels.top_k']`` (pools larger than this send only top-K candidates); the
    shipped default when the row is missing or invalid."""
    value = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.LABELS_TOP_K))
    ).scalar_one_or_none()
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_LABELS_TOP_K
    return parsed if parsed > 0 else DEFAULT_LABELS_TOP_K


async def ensure_label_embeddings(
    session: AsyncSession, llm: LlmClient, labels: Sequence[Label], *, embed_model: str
) -> None:
    """Lazily (re)embed the labels whose ``embedding`` is NULL or was produced by a different
    model than the current ``embed`` task model (the labels service nulls the embedding on
    create / rename / describe, so an edited label is re-embedded on first use). One batched
    ``llm.embed`` call; the rows are updated in place, not flushed (see the comment at the
    end)."""
    stale = [
        label for label in labels if label.embedding is None or label.embedding_model != embed_model
    ]
    if not stale:
        return
    result = await llm.embed(
        [label_embedding_text(label.name, label.description) for label in stale]
    )
    for label, vector in zip(stale, result.vectors, strict=True):
        label.embedding = vector
        label.embedding_model = result.usage.model
    # No flush: this can run before the ``label_paper`` LLM call (large-pool candidate
    # selection), and flushing would emit other pending rows — whose FK checks lock ``papers`` —
    # across that call. The next flush (the sub-step's write, the step's final flush, or the
    # commit) persists the embeddings.


async def example_titles_for_label(
    session: AsyncSession, label_id: UUID, *, limit: int = DEDUP_MAX_EXAMPLE_TITLES
) -> list[str]:
    """Up to ``limit`` titles of **library** papers currently carrying ``label_id`` (non-rejected
    rows), most recent first — the example papers sent in the ``label_dedup`` prompt. Rows on
    references never feed the dedup prompt."""
    rows = (
        await session.execute(
            select(Paper.title)
            .join(PaperLabel, PaperLabel.paper_id == Paper.id)
            .where(
                PaperLabel.label_id == label_id,
                PaperLabel.rejected.is_(False),
                Paper.in_library.is_(True),
            )
            .where(Paper.title.is_not(None))
            .order_by(PaperLabel.created_at.desc(), PaperLabel.id.desc())
            .limit(limit)
        )
    ).scalars()
    return [title for title in rows.all() if title]


async def create_label(
    session: AsyncSession,
    *,
    pool: LabelPool,
    name: str,
    description: str | None,
    embedding: list[float] | None,
    embedding_model: str | None,
    created_from_paper_id: UUID | None,
) -> tuple[Label, bool]:
    """Insert a new LLM-created label, or reuse the existing row on a name conflict.

    The insert carries ``ON CONFLICT DO NOTHING`` on the partial unique index
    ``uq_labels_pool_name`` (``(pool_id, lower(name)) WHERE merged_into IS NULL``), so two
    workers creating the same name concurrently do not fail: the loser's insert is a no-op and
    the row is re-selected. Returns ``(label, created)``."""
    normalized = normalize_label_name(name)
    stmt = pg_insert(Label).values(
        pool_id=pool.id,
        name=normalized,
        description=description,
        embedding=embedding,
        embedding_model=embedding_model,
        created_by=LabelCreatedBy.LLM,
        created_from_paper_id=created_from_paper_id,
    )
    stmt = stmt.on_conflict_do_nothing(
        index_elements=[Label.pool_id, func.lower(Label.name)],
        index_where=text("merged_into IS NULL"),
    )
    result = await session.execute(stmt)
    # A plain INSERT ... ON CONFLICT DO NOTHING (no RETURNING): rowcount is 1 when the row was
    # inserted, 0 when the conflict fired and the insert was skipped.
    created = cast("Any", result).rowcount == 1
    row = (
        await session.execute(
            select(Label).where(
                Label.pool_id == pool.id,
                func.lower(Label.name) == normalized.lower(),
                Label.merged_into.is_(None),
            )
        )
    ).scalar_one()
    # No explicit flush here either (the INSERT itself is emitted immediately; see apply.py).
    return row, created


async def resolve_proposed_label(
    session: AsyncSession,
    *,
    llm: LlmClient,
    prompts: PromptRepo,
    pool: LabelPool,
    name: str,
    description: str | None,
    labels: Sequence[Label],
    name_index: dict[str, Label],
    by_id: dict[UUID, Label],
    thresholds: LabelDedupThresholds,
    embed_model: str,
    paper: Paper,
) -> tuple[Label, bool] | None:
    """Resolve one proposed new label of ``pool`` to an existing label or a newly created one.

    Returns ``(label, created)``, or ``None`` when the name is empty after normalization (such a
    proposal cannot be stored and is skipped). Exact name/alias match first (through
    :func:`resolve_label_name`); then the embedding thresholds: above ``auto_merge`` the
    best-matching label wins, between ``ask_llm`` and ``auto_merge`` a ``label_dedup`` call
    decides, below ``ask_llm`` the label is created."""
    normalized = normalize_label_name(name)
    if not normalized:
        return None
    exact = resolve_label_name(normalized, name_index, by_id)
    if exact is not None:
        return exact, False

    await ensure_label_embeddings(session, llm, list(labels), embed_model=embed_model)
    proposal_embedding_result = await llm.embed(
        [label_embedding_text(normalized, description)], paper_id=paper.id
    )
    proposal_vector = proposal_embedding_result.vectors[0]
    embed_model_used = proposal_embedding_result.usage.model
    best: tuple[Label, float] | None = None
    for label in labels:
        if label.merged_into is not None or label.embedding is None:
            continue
        similarity = cosine_similarity(proposal_vector, label.embedding)
        if best is None or similarity > best[1]:
            best = (label, similarity)
    if best is not None and best[1] >= thresholds.auto_merge:
        return best[0], False
    if best is not None and best[1] >= thresholds.ask_llm:
        existing = best[0]
        existing_titles = await example_titles_for_label(session, existing.id)
        dedup_input = LabelDedupInput(
            label_a=DedupLabelView(
                name=normalized,
                description=description or "",
                example_titles=(paper.title or "",),
            ),
            label_b=DedupLabelView(
                name=existing.name,
                description=existing.description or "",
                example_titles=tuple(existing_titles),
            ),
        )
        messages, version = await load_and_render_label_dedup(prompts, dedup_input)
        dedup_result = await llm.complete_structured(
            task=LlmTask.LABEL_DEDUP,
            messages=messages,
            output_model=LabelDedupOutput,
            prompt_version=version,
            paper_id=paper.id,
        )
        if dedup_result.output.same:
            return existing, False
    return await create_label(
        session,
        pool=pool,
        name=normalized,
        description=description,
        embedding=proposal_vector,
        embedding_model=embed_model_used,
        created_from_paper_id=paper.id,
    )
