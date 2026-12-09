"""Aggregate counts for the Library sidebar and the paper page.

The redesigned sidebar shows the library presets with counts (All papers, Seeds, Explored,
Needs PDF, one count per label) and the paper page's collapsed rows show previews without
loading the lists ("References · 63 · 59 in library · 4 unresolved", "Cited by · 49", the
first line of the user's note). This module computes those numbers as **aggregate SQL** —
a handful of queries in total, no per-label / per-edge loop, nothing cached (cheap on the
live size: 10k papers, 450 in the library, 111 labels):

- :func:`library_counts` — ``GET /papers/counts`` (the sidebar's ``LibraryCounts``): the four
  preset counts in one conditional-aggregation query plus the per-effective-label counts (total
  and seeds) in one grouped query over
  :func:`paperz.library.query.effective_label_pairs_query` restricted to the library papers.
- :func:`paper_reference_counts` — a paper's ``ReferenceCounts`` (``PaperDetail.reference_counts``):
  total / linked / in-library / unresolved / unprocessed in one query, the
  per-effective-citation-type counts in one grouped query.
- :func:`paper_cited_by_count` — ``PaperDetail.cited_by_count``: one count query.
- :func:`paper_note_preview` — ``PaperDetail.note_preview``: the caller's own note's first
  non-empty line as plain text (one primary-key lookup); another user's note is never read.

"In the library" always means the resolved-only library predicate
(:func:`paperz.search.scope.library_predicate`), the same one ``GET /papers`` and the search's
``scope=library`` use. "Effective" labels/types reuse the shared rules:
:mod:`paperz.labels.effective` (human overrides, rejected excluded, merges resolved to their
target) and the citation-type rule of :func:`paperz.admin.outputs.edge_classifications` (a
``human`` classification row on an edge replaces its LLM rows entirely).
"""

import re
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from paperz.contracts.domain import ClassificationSource, PaperStatus
from paperz.library.query import effective_label_pairs_query
from paperz.models.analysis import CitationClassification, CitationType
from paperz.models.labels import PaperLabel
from paperz.models.papers import Citation, Paper
from paperz.models.users import UserPaperState
from paperz.schemas.papers import LibraryCounts, ReferenceCounts
from paperz.search.scope import library_predicate

__all__ = [
    "NOTE_PREVIEW_MAX_CHARS",
    "library_counts",
    "paper_cited_by_count",
    "paper_note_preview",
    "paper_reference_counts",
    "preview_of_note",
]

#: ``PaperDetail.note_preview`` never exceeds this many characters.
NOTE_PREVIEW_MAX_CHARS = 140

#: Cited-paper statuses the explore step never enqueues as a full ``process``
#: (:mod:`paperz.pipeline.steps.explore`): ``ready`` papers are already processed (at most their
#: expansion re-runs), ``needs_pdf`` / ``failed`` papers are never auto-enqueued.
_NOT_ENQUEUED = (PaperStatus.READY, PaperStatus.NEEDS_PDF, PaperStatus.FAILED)


async def library_counts(session: AsyncSession) -> LibraryCounts:
    """``GET /papers/counts``: the four preset counts in one query (conditional aggregation
    over the library predicate) and the per-effective-label counts in one grouped query —
    labels with no library paper simply do not appear in the GROUP BY result."""
    predicate = await library_predicate(session)
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(Paper.is_seed.is_(True)),
                func.count().filter(Paper.is_seed.is_(False)),
                func.count().filter(Paper.status == PaperStatus.NEEDS_PDF),
            ).where(predicate)
        )
    ).one()
    total, seeds, explored, needs_pdf = (int(value) for value in row)
    pairs = effective_label_pairs_query(PaperLabel.paper_id.in_(select(Paper.id).where(predicate)))
    # The seeds per label come from the same grouped query (a FILTER over the joined paper's
    # ``is_seed``), so a label's total and its seeds can never disagree.
    label_rows = await session.execute(
        select(
            pairs.c.label_id,
            func.count(func.distinct(pairs.c.paper_id)),
            func.count(func.distinct(pairs.c.paper_id)).filter(Paper.is_seed.is_(True)),
        )
        .join(Paper, Paper.id == pairs.c.paper_id)
        .group_by(pairs.c.label_id)
    )
    labels: dict[UUID, int] = {}
    label_seeds: dict[UUID, int] = {}
    for label_id, count, seed_count in label_rows.all():
        labels[label_id] = int(count)
        label_seeds[label_id] = int(seed_count)
    return LibraryCounts(
        all=total,
        seeds=seeds,
        explored=explored,
        needs_pdf=needs_pdf,
        labels=labels,
        label_seeds=label_seeds,
    )


async def paper_reference_counts(session: AsyncSession, paper_id: UUID) -> ReferenceCounts:
    """A paper's ``ReferenceCounts``: total / linked / in-library / unresolved / unprocessed in
    one conditional-aggregation query over its citing-side edges (``cited_id IN (library)`` is
    NULL-safe, so unresolved rows never count as in-library), and the per-effective-type
    counts in one grouped query.

    The effective-type rule is the one :func:`paperz.admin.outputs.edge_classifications`
    implements: when an edge has any ``human`` classification row, its ``human`` rows are the
    effective types (the LLM rows are overridden entirely); otherwise the ``llm`` rows are.
    Only active citation types are counted."""
    predicate = await library_predicate(session)
    cited_in_library = Citation.cited_id.in_(select(Paper.id).where(predicate))
    # The cited papers the explore step would enqueue as a full ``process`` for this paper as
    # a seed — not processed yet, and not parked/failed (never auto-enqueued), and never the
    # paper itself (self-citations). One edge per cited paper (unique ``(citing, cited)``
    # index), so counting edges counts papers.
    cited_unprocessed = and_(
        Citation.cited_id.in_(select(Paper.id).where(Paper.status.not_in(_NOT_ENQUEUED))),
        Citation.cited_id != paper_id,
    )
    row = (
        await session.execute(
            select(
                func.count(),
                func.count(Citation.cited_id),
                func.count().filter(cited_in_library),
                func.count().filter(Citation.cited_id.is_(None)),
                func.count().filter(cited_unprocessed),
            ).where(Citation.citing_id == paper_id)
        )
    ).one()
    total, linked, in_library, unresolved, unprocessed = (int(value) for value in row)
    # Aliased so the EXISTS keeps its own FROM when auto-correlated against the outer join
    # (which also reads ``citation_classifications``).
    human_row = aliased(CitationClassification, name="cc_human")
    human_exists = (
        select(1)
        .select_from(human_row)
        .where(
            human_row.citation_id == Citation.id,
            human_row.source == ClassificationSource.HUMAN,
        )
        .exists()
    )
    type_rows = await session.execute(
        select(CitationType.key, func.count())
        .join(CitationClassification, CitationClassification.citation_type_id == CitationType.id)
        .join(Citation, Citation.id == CitationClassification.citation_id)
        .where(
            Citation.citing_id == paper_id,
            CitationType.active.is_(True),
            # Effective rows: the edge's human rows when it has any, else its llm rows.
            or_(
                CitationClassification.source == ClassificationSource.HUMAN,
                ~human_exists,
            ),
        )
        .group_by(CitationType.key)
    )
    by_type = {key: int(count) for key, count in type_rows.all()}
    return ReferenceCounts(
        total=total,
        linked=linked,
        in_library=in_library,
        unresolved=unresolved,
        unprocessed=unprocessed,
        by_type=by_type,
    )


async def paper_cited_by_count(session: AsyncSession, paper_id: UUID) -> int:
    """``PaperDetail.cited_by_count``: edges where the paper is the cited side and the citing
    paper is in the library (the resolved-only library predicate), in one count query."""
    predicate = await library_predicate(session)
    row = await session.execute(
        select(func.count())
        .select_from(Citation)
        .where(
            Citation.cited_id == paper_id,
            Citation.citing_id.in_(select(Paper.id).where(predicate)),
        )
    )
    return int(row.scalar_one())


# --------------------------------------------------------------------------- note preview
# ---------------------------------------------------------------------------

# Markdown stripped from the note's first line so the preview is plain text: heading marks,
# list bullets, blockquote marks, links/images (kept as their text), bold/italic/code/strike
# marks. A single ``_`` is left alone (intra-word underscores are not emphasis in CommonMark
# and snake_case identifiers are common in notes).
_HEADING_RE = re.compile(r"^#{1,6}\s+")
_LIST_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_QUOTE_RE = re.compile(r"^>\s?")
_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1")
_ITALIC_RE = re.compile(r"\*\*(.+?)\*\*|\*(.+?)\*")
_CODE_RE = re.compile(r"`([^`]*)`")
_STRIKE_RE = re.compile(r"~~(.+?)~~")


def _plain_text(line: str) -> str:
    """One markdown line as plain text (see the regexes above); whitespace collapsed."""
    text = _HEADING_RE.sub("", line)
    text = _LIST_RE.sub("", text)
    text = _QUOTE_RE.sub("", text)
    text = _LINK_RE.sub(lambda match: match.group(1), text)
    text = _BOLD_RE.sub(lambda match: match.group(2), text)
    text = _ITALIC_RE.sub(lambda match: match.group(1) or match.group(2), text)
    text = _CODE_RE.sub(lambda match: match.group(1), text)
    text = _STRIKE_RE.sub(lambda match: match.group(1), text)
    return " ".join(text.split())


def preview_of_note(note_md: str | None) -> str | None:
    """The note's first non-empty line as plain text, at most
    :data:`NOTE_PREVIEW_MAX_CHARS` characters; ``None`` when the note is empty (``None`` or
    only blank lines)."""
    if note_md is None:
        return None
    for line in note_md.splitlines():
        preview = _plain_text(line)
        if preview:
            return preview[:NOTE_PREVIEW_MAX_CHARS]
    return None


async def paper_note_preview(session: AsyncSession, paper_id: UUID, user_id: UUID) -> str | None:
    """``PaperDetail.note_preview``: the **caller's own** note on the paper
    (``user_paper_state`` primary-key lookup), reduced to its first non-empty line as plain
    text (see :func:`preview_of_note`). Notes are private to their author — only the caller's
    row is read, so another user's note can never appear here."""
    row = await session.get(UserPaperState, (user_id, paper_id))
    return preview_of_note(row.note_md if row is not None else None)
