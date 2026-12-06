"""The pending reference checks (``reference_checks`` rows) and their LLM input (R6).

The deterministic layer records each ambiguous item here (:func:`record_check`); a re-parse
supersedes the paper's pending rows first (:func:`supersede_pending_checks`) and records the
new ones. The ``check_references`` analysis sub-step reads the pending rows
(:func:`pending_checks`), builds one typed :class:`~paperz.llm.defaults.references.
CheckReferencesInput` per chunk (:func:`check_input_items`) and applies the verdicts
(:mod:`paperz.references.apply`).
"""

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.parsing import ParsedReference
from paperz.contracts.references import (
    MAX_PENDING_CHECKS_PER_PAPER,
    ReferenceCheckKind,
    ReferenceCheckState,
)
from paperz.contracts.sources import SourceRef
from paperz.llm.defaults.references import CheckReferencesItem, ReferenceView
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.references.identifiers import sanitize_external_ids

__all__ = [
    "check_input_items",
    "is_change",
    "item_key_for_grobid",
    "item_key_for_s2",
    "pending_checks",
    "record_check",
    "reference_view_from_citation_edge",
    "reference_view_from_parsed",
    "reference_view_from_source_ref",
    "reference_view_from_stub",
    "supersede_pending_checks",
    "supersede_stale_pending_checks",
]


def item_key_for_grobid(ref: ParsedReference) -> str:
    """The item key of a GROBID reference: ``grobid:<xml:id>`` (the eval fixtures address items
    this way)."""
    return f"grobid:{ref.key}"


def item_key_for_s2(index: int, ref: SourceRef) -> str:
    """The item key of an S2 entry: its position in the reference list (the list is served
    from the same cache entry on re-runs, so the index is stable)."""
    return f"s2:{index}"


def _ids_dict(ids: Any) -> dict[str, str]:
    sanitized = sanitize_external_ids(ids)
    out: dict[str, str] = {}
    if sanitized.doi:
        out["doi"] = sanitized.doi
    if sanitized.arxiv_id:
        out["arxiv"] = sanitized.arxiv_id
    if sanitized.s2_id:
        out["s2"] = sanitized.s2_id
    if sanitized.pmid:
        out["pmid"] = sanitized.pmid
    if sanitized.pmcid:
        out["pmcid"] = sanitized.pmcid
    return out


def reference_view_from_parsed(ref: ParsedReference, *, source: str = "grobid") -> dict[str, Any]:
    """The ``reference_json`` payload of a parsed GROBID reference: what the paper wrote."""
    return {
        "title": ref.title,
        "authors": list(ref.authors),
        "year": ref.year,
        "venue": ref.venue,
        "url": ref.url,
        "ids": _ids_dict_from_parts(ref.doi, ref.arxiv_id, ref.pmid),
        "raw": ref.raw,
        "source": source,
    }


def _ids_dict_from_parts(doi: str | None, arxiv: str | None, pmid: str | None) -> dict[str, str]:
    from paperz.contracts.sources import ExternalIds

    return _ids_dict(ExternalIds(doi=doi, arxiv_id=arxiv, pmid=pmid))


def reference_view_from_source_ref(ref: SourceRef, *, source: str = "s2") -> dict[str, Any]:
    """The payload of an S2 reference entry."""
    return {
        "title": ref.title,
        "authors": list(ref.authors),
        "year": ref.year,
        "venue": None,
        "url": None,
        "ids": _ids_dict(ref.ids),
        "raw": ref.raw,
        "source": source,
    }


def reference_view_from_stub(paper: Paper, *, source: str = "s2") -> dict[str, Any]:
    """The candidate payload of a linked stub paper (the S2 link's target)."""
    return {
        "title": paper.title,
        "authors": [],
        "year": paper.year,
        "venue": paper.venue,
        "url": None,
        "ids": _ids_dict_from_parts(paper.doi, paper.arxiv_id, paper.pmid),
        "raw": None,
        "source": source,
    }


def reference_view_from_citation_edge(edge: Citation) -> dict[str, Any]:
    """The ``reference_json`` payload of an existing raw citation edge (as written)."""
    return {
        "title": edge.raw_title,
        "authors": [edge.raw_authors] if edge.raw_authors else [],
        "year": edge.raw_year,
        "venue": edge.raw_venue,
        "url": edge.raw_url,
        "ids": {},
        "raw": edge.raw_reference,
        "source": edge.sources[0] if edge.sources else None,
    }


async def supersede_pending_checks(session: AsyncSession, citing_id: UUID) -> int:
    """Delete the citing paper's **pending** checks (a re-parse supersedes them; decided rows
    are kept as history). Returns how many were deleted."""
    rows = (
        (
            await session.execute(
                select(ReferenceCheck).where(
                    ReferenceCheck.citing_id == citing_id,
                    ReferenceCheck.state == ReferenceCheckState.PENDING.value,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        await session.delete(row)
    if rows:
        await session.flush()
    return len(rows)


async def pending_checks(session: AsyncSession, citing_id: UUID) -> list[ReferenceCheck]:
    """The paper's pending checks, in a stable order."""
    return list(
        (
            await session.execute(
                select(ReferenceCheck)
                .where(
                    ReferenceCheck.citing_id == citing_id,
                    ReferenceCheck.state == ReferenceCheckState.PENDING.value,
                )
                .order_by(ReferenceCheck.created_at, ReferenceCheck.id)
            )
        )
        .scalars()
        .all()
    )


async def record_check(
    session: AsyncSession,
    *,
    citing_id: UUID,
    item_key: str,
    kind: ReferenceCheckKind,
    reference_json: dict[str, Any],
    candidate_json: dict[str, Any] | None = None,
    citation_id: UUID | None = None,
) -> ReferenceCheck | None:
    """Record one pending check. Idempotent per ``(citing_id, item_key)`` while pending (the
    partial unique index): re-recording the same item updates its payload instead of
    duplicating. Returns the row, or ``None`` when the paper already has
    :data:`~paperz.contracts.references.MAX_PENDING_CHECKS_PER_PAPER` pending checks."""
    existing = (
        await session.execute(
            select(ReferenceCheck).where(
                ReferenceCheck.citing_id == citing_id,
                ReferenceCheck.item_key == item_key,
                ReferenceCheck.state == ReferenceCheckState.PENDING.value,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        # citation_id is a pointer (re-pointed when its edge is merged away), not a payload
        # change - it is updated below but not counted as a change
        changed = (
            existing.kind != kind.value
            or existing.reference_json != reference_json
            or existing.candidate_json != candidate_json
        )
        existing.kind = kind.value
        existing.reference_json = reference_json
        existing.candidate_json = candidate_json
        existing.citation_id = citation_id
        if changed:
            existing._updated = True  # transient flag: callers count changed rows too
        return existing
    count = (
        await session.execute(
            select(ReferenceCheck.id).where(
                ReferenceCheck.citing_id == citing_id,
                ReferenceCheck.state == ReferenceCheckState.PENDING.value,
            )
        )
    ).all()
    if len(count) >= MAX_PENDING_CHECKS_PER_PAPER:
        return None
    row = ReferenceCheck(
        citing_id=citing_id,
        citation_id=citation_id,
        kind=kind.value,
        state=ReferenceCheckState.PENDING.value,
        item_key=item_key,
        reference_json=reference_json,
        candidate_json=candidate_json,
    )
    row._created = True  # transient flag: callers count only newly inserted rows
    session.add(row)
    await session.flush()
    return row


def is_change(row: ReferenceCheck | None) -> bool:
    """Whether :func:`record_check` actually changed the stored row: a newly inserted pending
    row, or an existing pending row whose payload was updated (a re-run with an identical
    payload is no change)."""
    return row is not None and (getattr(row, "_created", False) or getattr(row, "_updated", False))


async def supersede_stale_pending_checks(
    session: AsyncSession, citing_id: UUID, keep_item_keys: set[str]
) -> int:
    """Delete the citing paper's **pending** checks whose ``item_key`` is not in
    ``keep_item_keys`` (a re-run of the reconciliation supersedes only what the new plan no
    longer routes to the LLM check; decided rows are always kept as history). Returns how many
    were deleted."""
    rows = (
        (
            await session.execute(
                select(ReferenceCheck).where(
                    ReferenceCheck.citing_id == citing_id,
                    ReferenceCheck.state == ReferenceCheckState.PENDING.value,
                )
            )
        )
        .scalars()
        .all()
    )
    deleted = 0
    for row in rows:
        if row.item_key in keep_item_keys:
            continue
        await session.delete(row)
        deleted += 1
    if rows:
        await session.flush()
    return deleted


def _view_from_payload(payload: Mapping[str, Any] | None) -> ReferenceView:
    payload = payload or {}
    ids = payload.get("ids") or {}
    candidates = payload.get("written_candidates") or []
    return ReferenceView(
        title=payload.get("title"),
        authors=tuple(payload.get("authors") or []),
        year=payload.get("year"),
        venue=payload.get("venue"),
        url=payload.get("url"),
        ids={str(k): str(v) for k, v in ids.items() if v},
        source=payload.get("source"),
        written_candidates=tuple(
            _view_from_payload(candidate) for candidate in candidates if isinstance(candidate, dict)
        ),
        contexts=tuple(str(c) for c in payload.get("contexts") or []),
        no_written_evidence=bool(payload.get("no_written_evidence")),
        strong_written_match=bool(payload.get("strong_written_match")),
    )


class _CheckRowLike(Protocol):
    """The payload fields :func:`check_input_items` reads (``ReferenceCheck`` satisfies it; the
    eval devtool builds plain rows from the pure payload builders)."""

    @property
    def item_key(self) -> str: ...

    @property
    def reference_json(self) -> Mapping[str, Any] | None: ...

    @property
    def candidate_json(self) -> Mapping[str, Any] | None: ...


def check_input_items(rows: Sequence[_CheckRowLike]) -> list[CheckReferencesItem]:
    """The typed LLM input items of pending check rows (one per row, in order)."""
    return [
        CheckReferencesItem(
            item_id=row.item_key,
            reference=_view_from_payload(row.reference_json),
            candidate=(
                _view_from_payload(row.candidate_json) if row.candidate_json is not None else None
            ),
        )
        for row in rows
    ]


def dumps(payload: dict[str, Any] | None) -> str | None:
    """JSON-encode a payload for logs."""
    return None if payload is None else json.dumps(payload, ensure_ascii=False)
