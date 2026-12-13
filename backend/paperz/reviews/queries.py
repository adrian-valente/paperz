"""Read queries of the review engine (design §4.5, §6.8).

Selection and input loading for review builds:

- **pending labels** — non-merged labels with at least one effective ``paper_labels`` row on a
  **library** paper (the shared rule of :mod:`paperz.labels.effective`: non-rejected, no
  rejected sibling) created/updated after the page's ``built_through``, or flagged
  ``needs_full_rebuild`` (set by a merge);
- **the label's papers** — the effective ``paper_labels`` rows joined to their **library**
  papers, with the "labelled at" watermark timestamp (``greatest(created_at, updated_at)``);
- **review eligibility** — a paper feeds a review build when it was analyzed (it has a
  ``summaries`` row: tldr + contributions) or when it is abstract-only (parked at ``needs_pdf``
  with an abstract);
- **typed citation edges among the label's papers** — ``citations`` with both endpoints in the
  label, typed by the *effective* ``citation_classifications`` rows (human over LLM, like every
  other human override in paperz).
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import ScalarSelect

from paperz.contracts.domain import ClassificationSource
from paperz.labels import effective
from paperz.llm.defaults.reviews import ReviewEdgeView, ReviewPaperView
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
    Summary,
)
from paperz.models.labels import Label, PaperLabel
from paperz.models.papers import Citation, Paper
from paperz.models.reviews import ReviewPage

__all__ = [
    "LabelledPaper",
    "effective_primary_type_keys",
    "get_label",
    "get_page",
    "label_edges",
    "label_paper_rows",
    "latest_summaries",
    "library_citation_keys",
    "pending_label_count",
    "pending_labels",
    "pending_paper_count",
    "review_paper_view",
]

#: ``built_through`` fallback for the pending comparison when the label has no page yet: every
#: paper label counts as pending.
BUILT_THROUGH_EPOCH = text("'-infinity'::timestamptz")


@dataclass(frozen=True)
class LabelledPaper:
    """One effective ``paper_labels`` row with its paper and watermark timestamp."""

    row: PaperLabel
    paper: Paper
    labelled_at: datetime
    """``greatest(created_at, updated_at)`` of the row — a relabel counts as new."""


async def get_label(session: AsyncSession, label_id: UUID) -> Label | None:
    return await session.get(Label, label_id)


async def get_page(session: AsyncSession, label_id: UUID) -> ReviewPage | None:
    return await session.get(ReviewPage, label_id)


def _labelled_at(row: PaperLabel) -> datetime:
    return max(row.created_at, row.updated_at)


def _pending_rows_count() -> ScalarSelect[int]:
    """Correlated count of a label's effective ``paper_labels`` rows **on library papers** newer
    than its page's ``built_through`` (the query must outer-join ``review_pages`` on
    ``labels``)."""
    return (
        select(func.count())
        .select_from(PaperLabel)
        .join(Paper, Paper.id == PaperLabel.paper_id)
        .where(
            PaperLabel.label_id == Label.id,
            Paper.in_library.is_(True),
            PaperLabel.rejected.is_(False),
            effective.effective_row(),
            func.greatest(PaperLabel.created_at, PaperLabel.updated_at)
            > func.coalesce(ReviewPage.built_through, BUILT_THROUGH_EPOCH),
        )
        .scalar_subquery()
    )


async def pending_labels(session: AsyncSession) -> list[Label]:
    """The labels with pending papers (newly labelled since ``built_through``, or flagged
    ``needs_full_rebuild`` by a merge), oldest first (deterministic)."""
    stmt = (
        select(Label)
        .outerjoin(ReviewPage, ReviewPage.label_id == Label.id)
        .where(Label.merged_into.is_(None))
        .where(or_(ReviewPage.needs_full_rebuild.is_(True), _pending_rows_count() > 0))
        .order_by(Label.created_at, Label.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def pending_label_count(session: AsyncSession) -> int:
    """How many labels :func:`pending_labels` would return (``GET /reviews/status``)."""
    stmt = (
        select(func.count())
        .select_from(Label)
        .outerjoin(ReviewPage, ReviewPage.label_id == Label.id)
        .where(
            Label.merged_into.is_(None),
            or_(ReviewPage.needs_full_rebuild.is_(True), _pending_rows_count() > 0),
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def label_paper_rows(session: AsyncSession, label_id: UUID) -> list[LabelledPaper]:
    """All effective (non-rejected) ``paper_labels`` rows of the label **on library papers**,
    with their papers. Rows on references stay in the database but never feed a build."""
    stmt = (
        select(PaperLabel, Paper)
        .join(Paper, Paper.id == PaperLabel.paper_id)
        .where(
            PaperLabel.label_id == label_id,
            Paper.in_library.is_(True),
            PaperLabel.rejected.is_(False),
            effective.effective_row(),
        )
        .order_by(PaperLabel.id)
    )
    rows = (await session.execute(stmt)).all()
    return [
        LabelledPaper(row=row, paper=paper, labelled_at=_labelled_at(row)) for row, paper in rows
    ]


async def pending_paper_count(session: AsyncSession, label_id: UUID) -> int:
    """How many of the label's papers were labelled (or relabelled) after its page's
    ``built_through`` — the papers an incremental build would integrate (no page yet: all of
    them)."""
    stmt = (
        select(func.count())
        .select_from(PaperLabel)
        .join(Paper, Paper.id == PaperLabel.paper_id)
        .where(
            PaperLabel.label_id == label_id,
            Paper.in_library.is_(True),
            PaperLabel.rejected.is_(False),
            effective.effective_row(),
            func.greatest(PaperLabel.created_at, PaperLabel.updated_at)
            > func.coalesce(
                select(ReviewPage.built_through)
                .where(ReviewPage.label_id == label_id)
                .scalar_subquery(),
                BUILT_THROUGH_EPOCH,
            ),
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def library_citation_keys(session: AsyncSession) -> set[str]:
    """The citation keys of every **library** paper (``papers.in_library``) — the keys a review
    page may cite. Reference keys are never citable."""
    rows = await session.execute(
        select(Paper.citation_key).where(
            Paper.citation_key.is_not(None), Paper.in_library.is_(True)
        )
    )
    return {key for key in rows.scalars().all() if key is not None}


async def latest_summaries(session: AsyncSession, paper_ids: list[UUID]) -> dict[UUID, Summary]:
    """The newest ``summaries`` row per paper (highest version)."""
    if not paper_ids:
        return {}
    stmt = (
        select(Summary)
        .where(Summary.paper_id.in_(paper_ids))
        .order_by(Summary.paper_id, Summary.version.desc())
    )
    latest: dict[UUID, Summary] = {}
    for summary in (await session.execute(stmt)).scalars().all():
        latest.setdefault(summary.paper_id, summary)
    return latest


async def effective_primary_type_keys(
    session: AsyncSession, paper_ids: list[UUID]
) -> dict[UUID, str | None]:
    """The effective primary paper-type key per paper (human classification over LLM, design §3)."""
    if not paper_ids:
        return {}
    stmt = (
        select(PaperClassification, PaperType.key)
        .join(PaperType, PaperType.id == PaperClassification.primary_type_id)
        .where(PaperClassification.paper_id.in_(paper_ids))
        .order_by(PaperClassification.paper_id)
    )
    result: dict[UUID, str | None] = {}
    for classification, key in (await session.execute(stmt)).all():
        current = result.get(classification.paper_id)
        if current is None or classification.source == ClassificationSource.HUMAN:
            result[classification.paper_id] = key
    return {paper_id: result.get(paper_id) for paper_id in paper_ids}


async def label_edges(
    session: AsyncSession, paper_ids: list[UUID]
) -> list[tuple[UUID, UUID, tuple[str, ...]]]:
    """Typed citation edges among the given papers: ``(citing_id, cited_id, types)`` with the
    effective (human-over-LLM) citation-type keys, sorted."""
    if not paper_ids:
        return []
    stmt = (
        select(
            Citation.citing_id,
            Citation.cited_id,
            CitationClassification.citation_type_id,
            CitationClassification.source,
            CitationType.key,
        )
        .join(CitationClassification, CitationClassification.citation_id == Citation.id)
        .join(CitationType, CitationType.id == CitationClassification.citation_type_id)
        .where(Citation.citing_id.in_(paper_ids), Citation.cited_id.in_(paper_ids))
    )
    # Effective per (edge, type): a human row wins over the LLM row.
    effective_types: dict[tuple[UUID, UUID, UUID], str] = {}
    human: set[tuple[UUID, UUID, UUID]] = set()
    for citing, cited, type_id, source, key in (await session.execute(stmt)).all():
        if cited is None:  # unresolved references are not in-label edges
            continue
        edge = (citing, cited, type_id)
        if source == ClassificationSource.HUMAN:
            human.add(edge)
            effective_types[edge] = key
        elif edge not in effective_types and edge not in human:
            effective_types[edge] = key
    types_by_pair: dict[tuple[UUID, UUID], set[str]] = {}
    for (citing, cited, _type_id), key in effective_types.items():
        types_by_pair.setdefault((citing, cited), set()).add(key)
    return [
        (citing, cited, tuple(sorted(types)))
        for (citing, cited), types in sorted(types_by_pair.items())
    ]


def review_paper_view(
    labelled: LabelledPaper, summary: Summary | None, type_key: str | None
) -> ReviewPaperView:
    """One paper as sent to the review prompts: tldr + contributions for analyzed papers, the
    abstract (flagged ``abstract_basis``) for abstract-only papers."""
    paper = labelled.paper
    if summary is not None and summary.tldr:
        contributions = (
            summary.content.get("contributions") if isinstance(summary.content, dict) else None
        )
        return ReviewPaperView(
            citation_key=paper.citation_key or "",
            title=paper.title or "(untitled)",
            year=paper.year,
            type=type_key,
            tldr=summary.tldr or "",
            contributions=tuple(str(c) for c in contributions or []),
            abstract="",
            abstract_basis=False,
        )
    return ReviewPaperView(
        citation_key=paper.citation_key or "",
        title=paper.title or "(untitled)",
        year=paper.year,
        type=type_key,
        tldr="",
        contributions=(),
        abstract=paper.abstract or "",
        abstract_basis=True,
    )


def is_review_eligible(paper: Paper, has_summary: bool) -> bool:
    """Whether a paper feeds a review build: analyzed (has a summary — tldr + contributions) or
    abstract-only (an abstract is available, e.g. a paper parked at ``needs_pdf``; such papers
    are sent with their abstract and flagged ``abstract_basis``)."""
    return has_summary or paper.abstract is not None


def edge_views(
    edges: list[tuple[UUID, UUID, tuple[str, ...]]], keys_by_paper: dict[UUID, str]
) -> list[ReviewEdgeView]:
    """Convert id-based edges to key-based :class:`ReviewEdgeView`s, dropping edges whose
    endpoints have no citation key (those papers are excluded from the prompt input anyway)."""
    return [
        ReviewEdgeView(
            citing_key=keys_by_paper[citing], cited_key=keys_by_paper[cited], types=types
        )
        for citing, cited, types in edges
        if citing in keys_by_paper and cited in keys_by_paper
    ]
