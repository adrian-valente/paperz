"""Candidate labels for one pool's ``label_paper`` prompt, and name resolution (design §6.5c,
§4.5).

- :func:`load_active_pools` / :func:`load_pool_labels` / :func:`load_pool_aliases` are the plain
  ``SELECT`` loaders (no row locks — they run before the LLM call). :func:`load_auto_label_pools`
  is the same list minus the **manual pools** (``auto_label = false``): the LLM never labels
  them, so neither the sub-step nor the currency rule looks at them.
- :func:`select_candidates` implements the large-pool rule (design §6.5c): a pool with at most
  ``labels.top_k`` labels sends **all** of them; a larger pool sends the top-K by cosine
  similarity between the paper embedding (the ``papers.embedding`` row when it was produced by
  the current embed model, else a fresh embedding of title + abstract) and the label embeddings,
  **plus** the top-K most used labels (by non-rejected ``paper_labels`` count), so popular labels
  are always in the prompt even when their embedding is missing or far away.
- :func:`build_name_index` / :func:`resolve_label_name` map an LLM-returned name back to a label:
  case/whitespace-insensitive exact match on candidate names **and** aliases
  (``label_aliases``), following ``merged_into`` chains to the surviving label (design §9.5).
"""

from collections.abc import Awaitable, Callable, Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.llm import LlmClient
from paperz.labels.dedup import (
    build_name_index,
    cosine_similarity,
    ensure_label_embeddings,
    resolve_label_name,
)
from paperz.llm.defaults.labels import LabelCandidate
from paperz.models.labels import Label, LabelAlias, LabelPool, PaperLabel
from paperz.models.papers import Paper

__all__ = [
    "build_name_index",
    "label_aliases_by_id",
    "load_active_pools",
    "load_auto_label_pools",
    "load_pool_aliases",
    "load_pool_labels",
    "paper_text_for_embedding",
    "resolve_label_name",
    "select_candidates",
]


async def load_active_pools(session: AsyncSession) -> list[LabelPool]:
    """The active (non-archived) label pools, ordered by name. Archived pools stop receiving
    labellings but keep their labels (design §4.5)."""
    rows = (
        await session.execute(
            select(LabelPool).where(LabelPool.archived_at.is_(None)).order_by(LabelPool.name)
        )
    ).scalars()
    return list(rows.all())


async def load_auto_label_pools(session: AsyncSession) -> list[LabelPool]:
    """The active pools the LLM may label: ``auto_label = true``. Manual pools
    (``auto_label = false``, e.g. "My labels") are excluded — the ``label`` sub-step makes no
    ``label_paper`` call for them and writes no ``paper_pool_labelings`` row, and the currency
    rule treats their labelling as always current."""
    rows = (
        await session.execute(
            select(LabelPool)
            .where(LabelPool.archived_at.is_(None), LabelPool.auto_label.is_(True))
            .order_by(LabelPool.name)
        )
    ).scalars()
    return list(rows.all())


async def load_pool_labels(
    session: AsyncSession, pool_id: UUID, *, include_merged: bool = False
) -> list[Label]:
    """The labels of one pool, ordered by name. Merged labels (``merged_into`` set) are excluded
    unless ``include_merged`` — they are not candidates, but their names/aliases still resolve
    through the merge chain."""
    stmt = select(Label).where(Label.pool_id == pool_id)
    if not include_merged:
        stmt = stmt.where(Label.merged_into.is_(None))
    rows = (await session.execute(stmt.order_by(Label.name, Label.id))).scalars()
    return list(rows.all())


async def load_pool_aliases(session: AsyncSession, pool_id: UUID) -> list[LabelAlias]:
    """All ``label_aliases`` rows of the pool (``pool_id`` is stored on the alias row, so no
    join is needed)."""
    rows = (
        await session.execute(
            select(LabelAlias).where(LabelAlias.pool_id == pool_id).order_by(LabelAlias.alias)
        )
    ).scalars()
    return list(rows.all())


def label_aliases_by_id(aliases: Sequence[LabelAlias]) -> dict[UUID, tuple[str, ...]]:
    """``{label_id: (alias, ...)}`` for the candidate views."""
    out: dict[UUID, list[str]] = {}
    for alias in aliases:
        out.setdefault(alias.label_id, []).append(alias.alias)
    return {label_id: tuple(values) for label_id, values in out.items()}


def paper_text_for_embedding(paper: Paper, abstract: str) -> str:
    """The text embedded for candidate ranking when the paper has no usable ``papers.embedding``
    row: title + abstract (design §6.5c)."""
    return "\n\n".join(part for part in (paper.title or "", abstract) if part)


async def select_candidates(
    session: AsyncSession,
    *,
    labels: Sequence[Label],
    aliases: Sequence[LabelAlias],
    llm: LlmClient,
    embed_model: str,
    paper_embedding: Callable[[], Awaitable[list[float] | None]],
    top_k: int,
) -> tuple[LabelCandidate, ...]:
    """The candidate labels of one pool (``labels``, ``aliases``) sent to the ``label_paper``
    prompt.

    Pools with at most ``top_k`` labels send all of them. Larger pools send the top-K by cosine
    similarity to the paper embedding (label embeddings are (re)computed lazily first — see
    :func:`paperz.labels.dedup.ensure_label_embeddings`) **plus** the top-K most used labels
    (count of non-rejected ``paper_labels`` rows), so frequent labels stay visible even without
    an embedding. Candidate order: similarity rank first, then the extra most-used ones."""
    aliases_by_id = label_aliases_by_id(aliases)

    def view(label: Label) -> LabelCandidate:
        return LabelCandidate(
            name=label.name,
            description=label.description or "",
            aliases=aliases_by_id.get(label.id, ()),
        )

    if len(labels) <= top_k:
        return tuple(view(label) for label in labels)

    await ensure_label_embeddings(session, llm, list(labels), embed_model=embed_model)
    embedding = await paper_embedding()
    ranked: list[Label] = list(labels)
    if embedding is not None:
        ranked = sorted(
            (label for label in labels if label.embedding is not None),
            key=lambda label: (
                -cosine_similarity(embedding, label.embedding or []),
                label.name,
                str(label.id),
            ),
        )
    selected: list[Label] = list(ranked[:top_k])
    selected_ids = {label.id for label in selected}
    # Most used labels (non-rejected paper_labels count on **library** papers), best first;
    # appended when not already selected by similarity.
    usage = (
        await session.execute(
            select(PaperLabel.label_id, func.count().label("uses"))
            .join(Paper, Paper.id == PaperLabel.paper_id)
            .where(PaperLabel.label_id.in_([label.id for label in labels]))
            .where(PaperLabel.rejected.is_(False), Paper.in_library.is_(True))
            .group_by(PaperLabel.label_id)
            .order_by(func.count().desc())
        )
    ).all()
    by_id = {label.id: label for label in labels}
    most_used = [by_id[row.label_id] for row in usage if row.label_id in by_id]
    for label in most_used[:top_k]:
        if label.id not in selected_ids:
            selected.append(label)
            selected_ids.add(label.id)
    return tuple(view(label) for label in selected)
