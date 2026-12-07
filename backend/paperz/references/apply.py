"""Applying one LLM verdict of a pending reference check (R6).

The ``check_references`` sub-step calls :func:`apply_verdict` for every decided item:

- ``same_work`` — the candidate is the work the reference cites: keep/create the link. The
  edge (the check's ``citation_id`` when set, else a new one) gets ``cited_id``, the
  reference-as-written fields (``raw_reference`` / ``raw_*`` when still NULL) and the
  ``grobid`` source; a separate raw edge for the same item is merged in (contexts unioned,
  classifications moved — a human citation type is never lost) and deleted.
- ``different_work`` on a **``link_check``** — R6c: the S2 link is unlinked only with
  **positive evidence** that it is wrong (:func:`~paperz.contracts.references.
  basis_allows_unlink`): the model-stated ``basis`` must be ``implausible_candidate``, or
  ``contradicting_written_entry`` **and** the payload's best written entry is a strong title
  match of the candidate (:func:`paperz.references.written.strong_title_match` - the written
  title is equivalent/near-equivalent to the candidate's, but year/authors/venue/identifiers
  show another work). Any other ``different_work`` (no basis, or a contradicting basis without
  the strong match - absence of a matching written entry is NOT evidence against the link) keeps
  the link and only records the verdict. When the link IS unlinked, the written entry's raw edge
  is folded in only when that entry is the strong match - an unrelated nearest entry is never
  folded in or copied onto the edge. A stub created only for that link is deleted when it was
  never processed, is not a seed, has no other citing edge and was not added by a user —
  otherwise it is only unlinked and reported.
- ``different_work`` on a **``pair_mismatch``** — R6b split: in a pair mismatch the S2 entry is
  usually a genuine reference of the citing paper (only our pairing was wrong), so the S2 edge
  STAYS linked to the candidate with its own S2 data (no GROBID fields of the other work), and
  the written reference becomes/keeps its own edge, raw as written. The stub is never deleted.
  R9 exception (:func:`is_junk_candidate`): when the model states ``implausible_candidate`` AND
  the candidate is a generic record (a title of at most two words, no arXiv id: "Anomaly",
  "Google", "Cursor"), the S2 entry was S2's wrong resolution of this written reference, not a
  separate citation: the S2 edge is folded into the written reference's edge (contexts and
  classifications move over, none of its S2 data) and its stub goes through the deletion rule.
  When the check's own edge is the written raw edge, it is reused (never duplicated).
- ``not_a_reference`` — R6b: removes only the artifact side — a raw edge is deleted
  (classifications cascade); a linked S2 citation of another work is never removed.

Human citation-type rows are never modified anywhere in this module.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, SourceName
from paperz.contracts.references import (
    DifferentWorkBasis,
    ReferenceCheckKind,
    ReferenceCheckVerdict,
    basis_allows_unlink,
)
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.core.http import utcnow
from paperz.models.analysis import CitationClassification
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.dedup import find_existing
from paperz.pipeline.references import GROBID_SOURCE, context_elements, display_authors
from paperz.pipeline.upsert import upsert_paper
from paperz.references.identifiers import sanitize_external_ids
from paperz.references.written import generic_candidate_title, strong_title_match

__all__ = [
    "VerdictApplyResult",
    "apply_verdict",
    "is_junk_candidate",
    "maybe_delete_stub",
    "reapply_split_verdict",
]

logger = logging.getLogger(__name__)


@dataclass
class VerdictApplyResult:
    """What applying one verdict did."""

    verdict: ReferenceCheckVerdict
    linked: bool = False
    unlinked: bool = False
    split: bool = False
    """R6b: a ``pair_mismatch`` ``different_work`` split the pair - the S2 edge stayed linked and
    the written reference kept its own edge."""
    link_kept: bool = False
    """R6c: a ``link_check`` ``different_work`` whose basis does not allow unlinking - the verdict
    is recorded but the S2 link stays."""
    edge_deleted: bool = False
    merged_raw_edge: UUID | None = None
    stub_deleted: UUID | None = None
    stub_kept: UUID | None = None
    """A stub that was only unlinked (not deletable) — reported."""
    notes: list[str] = field(default_factory=list)


def _fill_raw_fields_from_payload(edge: Citation, payload: dict[str, Any]) -> None:
    """Fill the edge's ``raw_*`` columns from the reference-as-written payload where NULL."""
    if edge.raw_reference is None and payload.get("raw"):
        edge.raw_reference = payload["raw"]
    if edge.raw_title is None and payload.get("title"):
        edge.raw_title = payload["title"]
    if edge.raw_year is None and payload.get("year") is not None:
        edge.raw_year = payload["year"]
    if edge.raw_authors is None and payload.get("authors"):
        edge.raw_authors = display_authors(list(payload["authors"]))
    if edge.raw_venue is None and payload.get("venue"):
        edge.raw_venue = payload["venue"]
    if edge.raw_url is None and payload.get("url"):
        edge.raw_url = payload["url"]


def _add_source(edge: Citation, source: str) -> None:
    edge.sources = sorted(set(edge.sources or []) | {source})


async def _move_classifications(session: AsyncSession, from_edge: UUID, to_edge: Citation) -> None:
    """Move the classifications of a merged-away raw edge onto the surviving edge, keeping the
    ones the survivor already has (human rows included — never lost, never duplicated)."""
    rows = (
        (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == from_edge
                )
            )
        )
        .scalars()
        .all()
    )
    existing = {
        (row.citation_type_id, row.source)
        for row in (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == to_edge.id
                )
            )
        )
        .scalars()
        .all()
    }
    for row in rows:
        if (row.citation_type_id, row.source) in existing:
            continue
        row.citation_id = to_edge.id


async def _stub_has_human_data(session: AsyncSession, stub_id: UUID) -> bool:
    """R6 review decision: a stub carrying human data is never deleted - a non-empty
    ``user_paper_state.note_md``, any annotation, or any human-assigned label/classification
    override on it."""
    from paperz.contracts.domain import ClassificationSource
    from paperz.models.analysis import CitationClassification, PaperClassification
    from paperz.models.annotations import Annotation
    from paperz.models.labels import PaperLabel
    from paperz.models.users import UserPaperState

    note = (
        await session.execute(
            select(func.count())
            .select_from(UserPaperState)
            .where(
                UserPaperState.paper_id == stub_id,
                UserPaperState.note_md.is_not(None),
                func.length(UserPaperState.note_md) > 0,
            )
        )
    ).scalar_one()
    if note:
        return True
    annotations = (
        await session.execute(
            select(func.count()).select_from(Annotation).where(Annotation.paper_id == stub_id)
        )
    ).scalar_one()
    if annotations:
        return True
    human_labels = (
        await session.execute(
            select(func.count())
            .select_from(PaperLabel)
            .where(
                PaperLabel.paper_id == stub_id,
                PaperLabel.source == ClassificationSource.HUMAN,
            )
        )
    ).scalar_one()
    if human_labels:
        return True
    human_classifications = (
        await session.execute(
            select(func.count())
            .select_from(PaperClassification)
            .where(
                PaperClassification.paper_id == stub_id,
                PaperClassification.source == ClassificationSource.HUMAN,
            )
        )
    ).scalar_one()
    if human_classifications:
        return True
    edge_ids = (
        (await session.execute(select(Citation.id).where(Citation.cited_id == stub_id)))
        .scalars()
        .all()
    )
    if edge_ids:
        human_citation_rows = (
            await session.execute(
                select(func.count())
                .select_from(CitationClassification)
                .where(
                    CitationClassification.citation_id.in_(edge_ids),
                    CitationClassification.source == ClassificationSource.HUMAN,
                )
            )
        ).scalar_one()
        if human_citation_rows:
            return True
    return False


async def maybe_delete_stub(
    session: AsyncSession,
    stub_id: UUID,
    *,
    citing_id: UUID,
    exclude_edge_ids: Sequence[UUID] = (),
) -> bool:
    """The stub-deletion rule: delete the stub paper created only for one link when it was
    never processed, is not a seed, has no other citing edge (excluding ``exclude_edge_ids``
    - the edge currently being unlinked/merged, which may not be flushed yet under
    ``no_autoflush``), was not added by a user, and carries no human data (a note, an
    annotation, a human label/override). Returns whether the stub was deleted."""
    stub = await session.get(Paper, stub_id)
    if stub is None:
        return False
    if stub.is_seed or stub.added_by is not None:
        return False
    if stub.status != PaperStatus.QUEUED or stub.last_completed_step is not None:
        return False  # processed at least once
    query = select(func.count()).select_from(Citation).where(Citation.cited_id == stub_id)
    if exclude_edge_ids:
        query = query.where(Citation.id.not_in(list(exclude_edge_ids)))
    other_edges = (await session.execute(query)).scalar_one()
    if other_edges > 0:
        return False
    if await _stub_has_human_data(session, stub_id):
        return False  # human data on the stub: never deleted
    if await _stub_referenced_by_pending_check(session, stub_id):
        return False  # a pending check still needs this stub (same_work restores the link)
    await session.delete(stub)
    await session.flush()
    return True


async def _stub_referenced_by_pending_check(session: AsyncSession, stub_id: UUID) -> bool:
    """Whether a pending ``reference_checks`` row still references the stub - through its
    citation edge (the check's edge cites the stub) or through the candidate identifiers. A
    stub referenced by a pending check is never deleted: the verdict may need it to restore
    the link (``same_work``)."""
    from paperz.models.references import ReferenceCheck

    edge_ref = (
        await session.execute(
            select(func.count())
            .select_from(ReferenceCheck)
            .join(Citation, Citation.id == ReferenceCheck.citation_id)
            .where(Citation.cited_id == stub_id, ReferenceCheck.state == "pending")
        )
    ).scalar_one()
    if edge_ref:
        return True
    stub = await session.get(Paper, stub_id)
    if stub is None:
        return False
    ids = {
        k: v
        for k, v in {
            "doi": stub.doi,
            "arxiv": stub.arxiv_id,
            "s2": stub.s2_id,
            "pmid": stub.pmid,
            "pmcid": stub.pmcid,
        }.items()
        if v
    }
    if not ids:
        return False
    key_by_column = {"doi": "doi", "arxiv": "arxiv", "s2": "s2", "pmid": "pmid", "pmcid": "pmcid"}
    conds = [
        ReferenceCheck.candidate_json["ids"][json_key].astext == value
        for json_key, value in ((key_by_column[k], v) for k, v in ids.items() if k in key_by_column)
    ]
    if not conds:
        return False
    candidate_ref = (
        await session.execute(
            select(func.count())
            .select_from(ReferenceCheck)
            .where(ReferenceCheck.state == "pending")
            .where(or_(*conds))
        )
    ).scalar_one()
    return bool(candidate_ref)


async def _find_raw_edge_for_payload(
    session: AsyncSession,
    citing_id: UUID,
    payload: dict[str, Any],
    linked_edge_id: UUID | None,
) -> Citation | None:
    """The unresolved edge of the citing paper that matches the reference-as-written payload
    (by raw string, else title containment), excluding the linked edge itself."""
    from paperz.pipeline.references import canonical_title

    rows = (
        (
            await session.execute(
                select(Citation).where(Citation.citing_id == citing_id, Citation.cited_id.is_(None))
            )
        )
        .scalars()
        .all()
    )
    raw = payload.get("raw")
    if raw:
        for row in rows:
            if row.id != linked_edge_id and row.raw_reference == raw:
                return row
    url = payload.get("url")
    if url:
        # R9: a title-less written reference (a web page) is identified by its URL
        for row in rows:
            if row.id != linked_edge_id and row.raw_url == url:
                return row
    title = payload.get("title")
    if title:
        wanted = canonical_title(title)
        # R9: the raw edge a split created from this payload carries its title as raw_title
        # (its raw_reference is NULL when the payload had no raw string)
        year = payload.get("year")
        if wanted:
            for row in rows:
                if (
                    row.id != linked_edge_id
                    and row.raw_title
                    and canonical_title(row.raw_title) == wanted
                    and not (
                        isinstance(year, int)
                        and row.raw_year is not None
                        and abs(row.raw_year - year) > 1
                    )
                ):
                    return row
        if len(wanted) >= 8:
            for row in rows:
                if row.id == linked_edge_id:
                    continue
                hay = canonical_title(row.raw_reference or "")
                if len(hay) >= 8 and (wanted in hay or hay in wanted):
                    return row
    # no usable title/raw (a title-less GROBID entry): match by the authors as written - the
    # first author must be present and at least half of the surnames (common surnames alone
    # match unrelated raw edges)
    authors = payload.get("authors") or []
    if len(authors) >= 2:
        from paperz.pipeline.citation_keys import author_surname

        first = author_surname(authors[0])
        surnames = {author_surname(a).lower() for a in authors if author_surname(a)}
        if first and len(surnames) >= 2:
            for row in rows:
                if row.id == linked_edge_id:
                    continue
                hay = (row.raw_reference or "").lower()
                if first.lower() in hay and sum(1 for sn in surnames if sn in hay) * 2 >= len(
                    surnames
                ):
                    return row
    return None


async def _find_linked_edge_of_same_work(
    session: AsyncSession, citing_id: UUID, payload: dict[str, Any], linked_edge_id: UUID
) -> Citation | None:
    """A **linked** edge of the citing paper (other than the check's own edge) whose cited paper
    is the same work as the reference-as-written payload (its title essentially equal) — e.g.
    the GROBID side resolved the reference to its own stub while S2's link points at another stub
    of the same work. A ``same_work`` verdict folds the two into one edge."""
    from paperz.pipeline.references import titles_equivalent

    title = payload.get("title")
    if not title:
        return None
    rows = (
        (
            await session.execute(
                select(Citation).where(
                    Citation.citing_id == citing_id, Citation.cited_id.is_not(None)
                )
            )
        )
        .scalars()
        .all()
    )
    cited_ids = [r.cited_id for r in rows if r.cited_id is not None and r.id != linked_edge_id]
    if not cited_ids:
        return None
    papers = {
        p.id: p
        for p in (await session.execute(select(Paper).where(Paper.id.in_(cited_ids))))
        .scalars()
        .all()
    }
    for row in rows:
        if row.id == linked_edge_id or row.cited_id is None:
            continue
        cited = papers.get(row.cited_id)
        if cited is not None and cited.title and titles_equivalent(title, cited.title):
            return row
    return None


def _strong_written_match(payload: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """R6c guard: whether the payload's best written entry (the reference side came from a GROBID
    entry - ``grobid_key``) is a **strong title match** of the candidate
    (:func:`paperz.references.written.strong_title_match`). Only such a written entry can
    contradict the candidate; a no-written-evidence payload (the reference side is the S2 entry
    itself, no ``grobid_key``) is never a strong match."""
    if not payload.get("grobid_key"):
        return False
    return strong_title_match(payload.get("title"), candidate.get("title"))


def is_junk_candidate(basis: str | None, candidate: dict[str, Any]) -> bool:
    """R9: whether a ``different_work`` on a ``pair_mismatch`` / ``artifact_check`` removes the
    S2 link instead of only splitting the pair. Requires both the model's
    ``implausible_candidate`` basis and a deterministic confirmation: the candidate has no arXiv
    id and a generic title (:func:`paperz.references.written.generic_candidate_title`). A
    specific work the model calls implausible ("GPT-4 Technical Report") stays linked: it is
    most likely a separate genuine reference."""
    try:
        basis_enum = DifferentWorkBasis(basis) if basis else None
    except ValueError:
        return False
    if basis_enum is not DifferentWorkBasis.IMPLAUSIBLE_CANDIDATE:
        return False
    if (candidate.get("ids") or {}).get("arxiv"):
        return False
    return generic_candidate_title(candidate.get("title"))


def _same_written_text(a: Citation, b: Citation) -> bool:
    """Whether two raw edges carry the same reference as written (identical raw string, or the
    same canonical title)."""
    from paperz.pipeline.references import canonical_title

    if a.raw_reference and a.raw_reference == b.raw_reference:
        return True
    title_a = canonical_title(a.raw_title or "")
    return bool(title_a) and title_a == canonical_title(b.raw_title or "")


async def _fold_edge(session: AsyncSession, target: Citation, source: Citation) -> None:
    """Fold ``source`` into ``target`` and delete it: in-text contexts are unioned and the
    classifications move over (human rows included, never duplicated). No raw field or source of
    ``source`` is copied: ``target`` keeps the reference as written."""
    elements = context_elements(target.contexts)
    seen = {e["sentence"] for e in elements if isinstance(e.get("sentence"), str)}
    for element in context_elements(source.contexts):
        if isinstance(element.get("sentence"), str) and element["sentence"] not in seen:
            seen.add(element["sentence"])
            elements.append(element)
    target.contexts = elements
    await _move_classifications(session, source.id, target)
    await session.flush()
    await session.delete(source)
    await session.flush()


async def _linked_edge_for_candidate(
    session: AsyncSession, citing_id: UUID, candidate: dict[str, Any]
) -> Citation | None:
    """The citing paper's edge linked to the check's candidate (found by its identifiers)."""
    raw_ids = candidate.get("ids") or {}
    ids = sanitize_external_ids(
        ExternalIds(
            doi=raw_ids.get("doi"),
            arxiv_id=raw_ids.get("arxiv"),
            s2_id=raw_ids.get("s2"),
            pmid=raw_ids.get("pmid"),
            pmcid=raw_ids.get("pmcid"),
        )
    )
    if ids.is_empty():
        return None
    cited = await find_existing(
        session,
        SourcePaper(
            source=SourceName.S2,
            ids=ids,
            title=candidate.get("title"),
            authors=[SourceAuthor(name=n) for n in candidate.get("authors") or []],
            year=candidate.get("year"),
            venue=candidate.get("venue"),
        ),
    )
    if cited is None:
        return None
    return (
        await session.execute(
            select(Citation).where(Citation.citing_id == citing_id, Citation.cited_id == cited.id)
        )
    ).scalar_one_or_none()


async def _finish_split(
    session: AsyncSession,
    check: ReferenceCheck,
    edge: Citation | None,
    payload: dict[str, Any],
    candidate: dict[str, Any],
    basis: str | None,
    result: VerdictApplyResult,
    *,
    create_missing: bool = True,
) -> None:
    """Apply a ``different_work`` on a ``pair_mismatch`` / ``artifact_check``: the written
    reference gets (or keeps) its own raw edge; the S2 edge stays linked unless the candidate is
    junk (:func:`is_junk_candidate`), in which case it is folded into the written edge.

    ``create_missing=False`` (the re-apply path) never creates a written edge: a junk S2 edge
    whose written edge cannot be found is unlinked in place and becomes the written reference."""
    citing_id = check.citing_id
    result.split = True
    written: Citation | None = None
    if edge is not None and edge.cited_id is None:
        # the check's edge is the GROBID side's raw edge: it IS the written reference; an
        # identical raw edge left by an earlier split folds into it
        _fill_raw_fields_from_payload(edge, payload)
        written = edge
        twin = await _find_raw_edge_for_payload(session, citing_id, payload, edge.id)
        if twin is not None and _same_written_text(twin, edge):
            await _fold_edge(session, edge, twin)
            result.merged_raw_edge = twin.id
    else:
        if edge is not None:
            result.notes.append(
                "pair split: the S2 link stays linked; the written reference keeps its own edge"
            )
        raw_match = await _find_raw_edge_for_payload(
            session, citing_id, payload, edge.id if edge is not None else None
        )
        if raw_match is not None:
            _fill_raw_fields_from_payload(raw_match, payload)
            written = raw_match
        elif create_missing:
            # no raw edge for the written reference yet: create it, as written
            written = Citation(
                citing_id=citing_id,
                cited_id=None,
                raw_reference=payload.get("raw"),
                sources=[GROBID_SOURCE],
                contexts=[
                    {"sentence": sentence, "source": GROBID_SOURCE}
                    for sentence in (payload.get("contexts") or [])
                ],
                raw_title=payload.get("title"),
                raw_year=payload.get("year"),
                raw_authors=display_authors(list(payload.get("authors") or [])) or None,
                raw_venue=payload.get("venue"),
                raw_url=payload.get("url"),
            )
            session.add(written)
            await session.flush()
            result.merged_raw_edge = written.id
    if is_junk_candidate(basis, candidate):
        s2_edge = (
            edge
            if edge is not None and edge.cited_id is not None
            else await _linked_edge_for_candidate(session, citing_id, candidate)
        )
        if s2_edge is not None and (written is None or s2_edge.id != written.id):
            stub_id = s2_edge.cited_id
            s2_edge_id = s2_edge.id
            if written is not None:
                if check.citation_id == s2_edge_id:
                    check.citation_id = written.id
                await _fold_edge(session, written, s2_edge)
                result.notes.append(
                    "junk S2 candidate: its link was folded into the written reference"
                )
            else:
                # re-apply without a findable written edge: the S2 edge becomes it, unlinked
                s2_edge.cited_id = None
                _fill_raw_fields_from_payload(s2_edge, payload)
                _add_source(s2_edge, GROBID_SOURCE)
                await session.flush()
                result.notes.append("junk S2 candidate: unlinked in place, kept as written")
            result.unlinked = True
            if stub_id is not None and await maybe_delete_stub(
                session, stub_id, citing_id=citing_id, exclude_edge_ids=[s2_edge_id]
            ):
                result.stub_deleted = stub_id
            elif stub_id is not None:
                result.stub_kept = stub_id
                result.notes.append(f"stub {stub_id} kept (not deletable)")
    await session.flush()


async def reapply_split_verdict(
    session: AsyncSession, check: ReferenceCheck
) -> VerdictApplyResult | None:
    """R9: re-run an already decided ``different_work`` split (``pair_mismatch`` /
    ``artifact_check``) under the current rules, without changing the decision or calling the
    LLM - the junk-candidate unlink and the written-edge reuse. Returns ``None`` when the row is
    not such a decision or its edge is gone; idempotent."""
    if check.state != "decided" or check.verdict != ReferenceCheckVerdict.DIFFERENT_WORK.value:
        return None
    if check.kind not in (
        ReferenceCheckKind.PAIR_MISMATCH.value,
        ReferenceCheckKind.ARTIFACT_CHECK.value,
    ):
        return None
    if check.citation_id is None:
        return None
    edge = await session.get(Citation, check.citation_id)
    if edge is None:
        return None
    result = VerdictApplyResult(verdict=ReferenceCheckVerdict.DIFFERENT_WORK)
    await _finish_split(
        session,
        check,
        edge,
        dict(check.reference_json or {}),
        dict(check.candidate_json or {}),
        check.basis,
        result,
        create_missing=False,
    )
    return result


async def apply_verdict(
    session: AsyncSession,
    check: ReferenceCheck,
    *,
    verdict: ReferenceCheckVerdict,
    basis: str | None = None,
    work_kind: str | None,
    confidence: float | None,
    reason: str | None,
    model: str | None,
    prompt_version: str | None,
    decided_at: datetime | None = None,
) -> VerdictApplyResult:
    """Record the verdict on the check row and apply it to the citation edge (see the module
    docstring)."""
    result = VerdictApplyResult(verdict=verdict)
    payload: dict[str, Any] = dict(check.reference_json or {})
    candidate: dict[str, Any] = dict(check.candidate_json) if check.candidate_json else {}
    citing_id = check.citing_id

    check.state = "decided"
    check.verdict = verdict.value
    check.basis = basis
    check.work_kind = work_kind
    check.confidence = confidence
    check.reason = reason
    check.model = model
    check.prompt_version = prompt_version
    check.decided_at = decided_at or utcnow()
    # flush the decided state: the stub-deletion rule must not see this check as pending
    # (under no_autoflush the UPDATE would otherwise stay unflushed and block the deletion)
    await session.flush()

    edge: Citation | None = None
    if check.citation_id is not None:
        edge = await session.get(Citation, check.citation_id)

    if verdict is ReferenceCheckVerdict.SAME_WORK:
        result.linked = True
        cited: Paper | None = None
        ids = sanitize_external_ids(
            ExternalIds(
                doi=candidate.get("ids", {}).get("doi"),
                arxiv_id=candidate.get("ids", {}).get("arxiv"),
                s2_id=candidate.get("ids", {}).get("s2"),
                pmid=candidate.get("ids", {}).get("pmid"),
                pmcid=candidate.get("ids", {}).get("pmcid"),
            )
        )
        if not ids.is_empty():
            source_paper = SourcePaper(
                source=SourceName.S2,
                ids=ids,
                title=candidate.get("title"),
                authors=[SourceAuthor(name=n) for n in candidate.get("authors") or []],
                year=candidate.get("year"),
                venue=candidate.get("venue"),
            )
            cited = await find_existing(session, source_paper)
            if cited is None:
                paper = await session.get(Paper, citing_id)
                result_paper = await upsert_paper(session, source_paper, discovered_from=citing_id)
                cited = result_paper.paper
                if result_paper.created and paper is not None:
                    cited.min_depth = (paper.min_depth or 0) + 1
        if cited is not None and cited.id == citing_id:
            cited = None  # self-reference: no link
        if cited is not None:
            existing = (
                await session.execute(
                    select(Citation).where(
                        Citation.citing_id == citing_id, Citation.cited_id == cited.id
                    )
                )
            ).scalar_one_or_none()
            if existing is not None and edge is not None and existing.id != edge.id:
                # A separate raw edge for this item exists: merge it into the linked edge.
                _move = existing
                elements = context_elements(_move.contexts)
                seen = {e["sentence"] for e in elements if isinstance(e.get("sentence"), str)}
                for element in context_elements(edge.contexts):
                    if isinstance(element.get("sentence"), str) and element["sentence"] not in seen:
                        seen.add(element["sentence"])
                        elements.append(element)
                _move.contexts = elements
                _add_source(_move, GROBID_SOURCE)
                _fill_raw_fields_from_payload(_move, payload)
                await _move_classifications(session, edge.id, _move)
                await session.delete(edge)
                result.merged_raw_edge = edge.id
                edge = _move
            if edge is None:
                if existing is not None:
                    # R6b: the check had no edge pointer but this citing paper already links the
                    # candidate - reuse that edge instead of inserting a duplicate
                    edge = existing
                else:
                    edge = Citation(citing_id=citing_id, cited_id=cited.id, contexts=[])
                    session.add(edge)
                    await session.flush()
                    check.citation_id = edge.id
            edge.cited_id = cited.id
            _fill_raw_fields_from_payload(edge, payload)
            _add_source(edge, GROBID_SOURCE)
            if candidate.get("source"):
                _add_source(edge, str(candidate["source"]))
            # a separate raw edge for the same written reference (the pair's GROBID side, kept
            # as written while the check was pending) folds into the linked edge — one edge
            raw_match = await _find_raw_edge_for_payload(session, citing_id, payload, edge.id)
            if raw_match is None and cited.title and payload.get("title"):
                # a linked duplicate edge of the same work folds in only when the candidate
                # itself is the reference's work (same_work is genuine) - never fold away an
                # unrelated edge just because its cited title resembles the payload
                from paperz.pipeline.references import titles_equivalent

                if titles_equivalent(str(payload["title"]), cited.title):
                    raw_match = await _find_linked_edge_of_same_work(
                        session, citing_id, payload, edge.id
                    )
            if raw_match is not None:
                elements = context_elements(raw_match.contexts)
                seen = {e["sentence"] for e in elements if isinstance(e.get("sentence"), str)}
                for element in context_elements(edge.contexts):
                    if isinstance(element.get("sentence"), str) and element["sentence"] not in seen:
                        seen.add(element["sentence"])
                        elements.append(element)
                edge.contexts = elements
                edge.sources = sorted(set(edge.sources or []) | set(raw_match.sources or []))
                for column in ("raw_title", "raw_year", "raw_authors", "raw_venue", "raw_url"):
                    if getattr(edge, column) is None and getattr(raw_match, column) is not None:
                        setattr(edge, column, getattr(raw_match, column))
                if edge.raw_reference is None:
                    edge.raw_reference = raw_match.raw_reference
                await _move_classifications(session, raw_match.id, edge)
                absorbed_stub = raw_match.cited_id if raw_match.cited_id != edge.cited_id else None
                await session.delete(raw_match)
                if absorbed_stub is not None:
                    # the absorbed linked edge's stub goes through the deletion rule
                    await maybe_delete_stub(
                        session, absorbed_stub, citing_id=citing_id, exclude_edge_ids=[raw_match.id]
                    )
                result.merged_raw_edge = raw_match.id
        else:
            # No usable candidate ids: keep the reference as written (raw edge).
            if edge is None:
                edge = Citation(citing_id=citing_id, cited_id=None, contexts=[])
                session.add(edge)
                await session.flush()
                check.citation_id = edge.id
            _fill_raw_fields_from_payload(edge, payload)
            _add_source(edge, GROBID_SOURCE)
        await session.flush()
        return result

    check_kind = None
    try:
        check_kind = ReferenceCheckKind(check.kind)
    except ValueError:
        check_kind = None

    if verdict is ReferenceCheckVerdict.DIFFERENT_WORK:
        if check_kind in (ReferenceCheckKind.PAIR_MISMATCH, ReferenceCheckKind.ARTIFACT_CHECK):
            # R6b split semantics: in a pair_mismatch (or a gray artifact paired with an S2
            # entry) the S2 entry is usually a genuine reference of the citing paper - only OUR
            # pairing was wrong. The S2 edge STAYS linked to the candidate (with its own S2 data
            # only - no GROBID fields of the other work), and the written reference
            # becomes/keeps its own edge, raw as written. R9: a junk candidate's S2 edge is
            # folded into the written edge instead (see _finish_split).
            await _finish_split(session, check, edge, payload, candidate, basis, result)
            return result
        # link_check (and any other kind): the S2 link itself is judged wrong - R6c: unlink ONLY
        # with positive evidence (an allowed basis; a contradicting basis additionally needs the
        # strong title match). Otherwise the verdict is recorded but the link stays.
        strong = _strong_written_match(payload, candidate)
        try:
            basis_enum = DifferentWorkBasis(basis) if basis else None
        except ValueError:
            basis_enum = None
        if not basis_allows_unlink(basis) or (
            basis_enum is DifferentWorkBasis.CONTRADICTING_WRITTEN_ENTRY and not strong
        ):
            result.link_kept = True
            result.notes.append(
                f"different_work recorded but the link stays: basis {basis!r} "
                + (
                    "is not an allowed unlink basis"
                    if not basis_allows_unlink(basis)
                    else "contradicting_written_entry without a strong written title match"
                )
            )
            await session.flush()
            return result
        if edge is not None:
            stub_id = edge.cited_id
            if stub_id is not None:
                edge.cited_id = None
                result.unlinked = True
                # the unlinked edge keeps the reference as written (raw, with its URL)
                _fill_raw_fields_from_payload(edge, payload)
                if strong:
                    # R6c: the written entry's own raw edge is folded into the unlinked edge only
                    # when that entry IS the strong title match of the candidate - one written
                    # reference never produces two edges (contexts, sources and classifications
                    # move over, human rows included). An unrelated nearest written entry is
                    # never folded in or deleted.
                    raw_match = await _find_raw_edge_for_payload(
                        session, citing_id, payload, edge.id
                    )
                    if raw_match is not None:
                        elements = context_elements(edge.contexts)
                        seen = {
                            e["sentence"] for e in elements if isinstance(e.get("sentence"), str)
                        }
                        for element in context_elements(raw_match.contexts):
                            if (
                                isinstance(element.get("sentence"), str)
                                and element["sentence"] not in seen
                            ):
                                seen.add(element["sentence"])
                                elements.append(element)
                        edge.contexts = elements
                        edge.sources = sorted(
                            set(edge.sources or []) | set(raw_match.sources or [])
                        )
                        for column in (
                            "raw_title",
                            "raw_year",
                            "raw_authors",
                            "raw_venue",
                            "raw_url",
                        ):
                            if (
                                getattr(edge, column) is None
                                and getattr(raw_match, column) is not None
                            ):
                                setattr(edge, column, getattr(raw_match, column))
                        if edge.raw_reference is None:
                            edge.raw_reference = raw_match.raw_reference
                        await _move_classifications(session, raw_match.id, edge)
                        await session.delete(raw_match)
                        result.merged_raw_edge = raw_match.id
                # the edge being unlinked is excluded from the "other citing edge" count,
                # so the rule fires even under no_autoflush (the UPDATE is not flushed yet)
                if stub_id is not None and await maybe_delete_stub(
                    session, stub_id, citing_id=citing_id, exclude_edge_ids=[edge.id]
                ):
                    result.stub_deleted = stub_id
                else:
                    result.stub_kept = stub_id
                    result.notes.append(f"stub {stub_id} kept (not deletable)")
            else:
                _fill_raw_fields_from_payload(edge, payload)
        await session.flush()
        return result

    # not_a_reference: remove only the artifact side - never a linked S2 citation of another
    # work (R6b). A raw edge is the artifact's own edge and is deleted (classifications
    # cascade); a linked edge keeps its link, and only a separate raw edge of the same payload
    # is removed.
    if edge is not None:
        if edge.cited_id is None:
            await session.delete(edge)
            await session.flush()
            result.edge_deleted = True
        else:
            result.notes.append(
                "not_a_reference: the linked S2 citation stays (only the artifact side is removed)"
            )
            raw_match = await _find_raw_edge_for_payload(session, citing_id, payload, edge.id)
            if raw_match is not None:
                await session.delete(raw_match)
                await session.flush()
                result.edge_deleted = True
    await session.flush()
    return result
