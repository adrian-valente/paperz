"""Applying the reconciliation plan to the database, and loading S2's reference list without
the network (R6).

The parse step calls :func:`reconcile_s2_edges` after
:func:`~paperz.pipeline.references.apply_grobid_references`: the GROBID side is applied there
(artifact triage, matching, stubs, raw edges, pending checks), this module applies the S2
side of the plan — merging duplicate edges into one, deleting noise/artifact edges of
identifier-less S2 entries on a parsed paper, and recording the pending checks.

S2's reference list is read **without the network**: from the response cache
(:func:`s2_refs_from_cache`, the ``s2:paper:<id>`` / ``s2:refs:<id>`` entries the resolve step's
batch call left in ``external_cache``), else reconstructed from the paper's current S2 edges
(:func:`s2_refs_from_edges`). The re-derivation devtool and the eval tests use the same
loaders.
"""

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.parsing import ParsedDocument, ParsedReference
from paperz.contracts.references import MAX_PENDING_CHECKS_PER_PAPER, ReferenceCheckKind
from paperz.contracts.repos import CacheRepo
from paperz.contracts.sources import (
    ExternalIds,
    SourceAuthor,
    SourcePaper,
    SourceRef,
)
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.dedup import find_existing
from paperz.pipeline.references import (
    GROBID_SOURCE,
    canonical_title,
    context_elements,
    created_edge_ids,
    fill_raw_reference_fields,
    merge_mentions,
    synthesize_raw_reference,
)
from paperz.pipeline.upsert import upsert_paper
from paperz.references.checks import (
    is_change,
    item_key_for_s2,
    record_check,
)
from paperz.references.identifiers import sanitize_external_ids
from paperz.references.pairing import s2_title_is_short_or_venue_like
from paperz.references.triage import Plan
from paperz.references.written import s2_check_payloads

__all__ = [
    "ReconciliationStats",
    "load_s2_refs",
    "reconcile_s2_edges",
    "s2_refs_from_cache",
    "s2_refs_from_edges",
]

logger = logging.getLogger(__name__)


@dataclass
class ReconciliationStats:
    """What :func:`reconcile_s2_edges` did."""

    s2_items: int = 0
    merged_into_grobid: int = 0
    """Id-less S2 entries folded into their GROBID pair's edge (raw row deleted)."""
    duplicate_edges_merged: int = 0
    """Separate raw edges of a paired GROBID reference folded into the S2-linked edge."""
    noise_dropped: int = 0
    """Unpaired id-less S2 entries of a parsed paper (raw rows deleted)."""
    checks_recorded: int = 0
    pending_superseded: int = 0
    samples: list[str] = field(default_factory=list)


def _ids_of(paper: Paper) -> ExternalIds:
    return ExternalIds(
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        s2_id=paper.s2_id,
        pmid=paper.pmid,
        pmcid=paper.pmcid,
    )


async def s2_refs_from_cache(cache: CacheRepo, ids: ExternalIds) -> list[SourceRef] | None:
    """S2's reference list of the paper from the response cache — a pure read, no HTTP.
    Prefers a full ``s2:paper:<id>`` entry (the resolve step's batch call stores one with the
    embedded references), then a ``s2:refs:<id>`` entry (the ``/references`` fallback)."""
    if cache is None:
        return None
    partial: list[SourceRef] | None = None
    for identifier in ids.identifiers():
        paper_key = f"s2:paper:{identifier.kind.value}:{identifier.value}"
        refs_key = f"s2:refs:{identifier.kind.value}:{identifier.value}"
        for key in (paper_key, refs_key):
            cached = await cache.get(key)
            if cached is None:
                continue
            try:
                payload = json.loads(cached.body)
            except ValueError:
                continue
            if key == refs_key:
                if payload is None:
                    continue
                if isinstance(payload, list):
                    refs: list[SourceRef] = []
                    for item in payload:
                        try:
                            refs.append(SourceRef.model_validate(item))
                        except ValidationError:
                            continue  # a malformed entry is skipped, not fatal
                    return refs
                continue
            if isinstance(payload, dict):
                try:
                    paper = SourcePaper.model_validate(payload)
                except ValidationError:
                    continue  # a corrupt/hand-edited cache row: fall back to the edges
                if paper.references is not None:
                    out_refs: list[SourceRef] = []
                    for item in paper.references:
                        try:
                            out_refs.append(
                                item
                                if isinstance(item, SourceRef)
                                else SourceRef.model_validate(item)
                            )
                        except ValidationError:
                            continue
                    return out_refs
                if partial is None and paper.title:
                    partial = []
    return partial


async def s2_refs_from_edges(session: AsyncSession, citing_id: UUID) -> list[SourceRef]:
    """S2's reference list reconstructed from the paper's current S2-sourced citation edges
    (the fallback when the cache has no reference list — e.g. BERT): linked edges give the
    cited stub's ids/title/year (no authors, as the live reconstruction had), raw edges give
    their stored fields."""
    edges = (
        (
            await session.execute(
                select(Citation)
                .where(Citation.citing_id == citing_id)
                .order_by(Citation.created_at, Citation.id)
            )
        )
        .scalars()
        .all()
    )
    cited_ids = [e.cited_id for e in edges if e.cited_id is not None]
    papers = (
        {
            p.id: p
            for p in (await session.execute(select(Paper).where(Paper.id.in_(cited_ids))))
            .scalars()
            .all()
        }
        if cited_ids
        else {}
    )
    out: list[SourceRef] = []
    for edge in edges:
        if SourceName.S2.value not in (edge.sources or []):
            continue
        if edge.cited_id is not None and edge.cited_id in papers:
            cited = papers[edge.cited_id]
            out.append(
                SourceRef(
                    ids=_ids_of(cited),
                    title=cited.title,
                    year=cited.year,
                    raw=edge.raw_reference,
                )
            )
        else:
            out.append(
                SourceRef(
                    ids=ExternalIds(),
                    title=edge.raw_title,
                    year=edge.raw_year,
                    authors=[edge.raw_authors] if edge.raw_authors else [],
                    raw=edge.raw_reference,
                )
            )
    return out


async def load_s2_refs(
    cache: CacheRepo | None, session: AsyncSession, paper: Paper
) -> list[SourceRef]:
    """S2's reference list of ``paper`` without the network: the response cache first, else
    the paper's current S2 edges."""
    ids = _ids_of(paper)
    if cache is not None and not ids.is_empty():
        refs = await s2_refs_from_cache(cache, ids)
        if refs is not None:
            return refs
    return await s2_refs_from_edges(session, paper.id)


def _compose_raw(ref: SourceRef) -> str | None:
    """The raw string the resolve step stores for an id-less S2 reference (same composition)."""
    parts: list[str] = []
    if ref.authors:
        parts.append(", ".join(ref.authors))
    if ref.title:
        parts.append(ref.title)
    if ref.year is not None:
        parts.append(f"({ref.year})")
    return ". ".join(parts) or None


def _edge_text_matches(edge: Citation, text: str | None, title: str | None) -> bool:
    if text and edge.raw_reference == text:
        return True
    return bool(title and edge.raw_title and edge.raw_title == title)


async def _find_stub(session: AsyncSession, ids: ExternalIds) -> Paper | None:
    """The paper owning any of the (sanitized) ids, by unique column."""
    from sqlalchemy import or_

    clauses = []
    if ids.doi:
        clauses.append(Paper.doi == ids.doi)
    if ids.arxiv_id:
        clauses.append(Paper.arxiv_id == ids.arxiv_id)
    if ids.s2_id:
        clauses.append(Paper.s2_id == ids.s2_id)
    if ids.pmid:
        clauses.append(Paper.pmid == ids.pmid)
    if ids.pmcid:
        clauses.append(Paper.pmcid == ids.pmcid)
    if not clauses:
        return None
    return (await session.execute(select(Paper).where(or_(*clauses)))).scalars().first()


async def reconcile_s2_edges(
    session: AsyncSession,
    *,
    citing: Paper,
    doc: ParsedDocument,
    s2_refs: list[SourceRef],
    plan: Plan,
    depth: int = 0,
) -> ReconciliationStats:
    """Apply the S2 side of the reconciliation plan (see the module docstring). Idempotent:
    existing edges are matched, never duplicated.

    R6b: the pending checks' payloads are built by the shared production builder
    (:func:`paperz.references.written.s2_check_payloads`) - a ``link_check`` carries the best
    **written** reference(s) of the paper, not the S2 entry itself."""
    stats = ReconciliationStats(s2_items=len(s2_refs))
    # NOTE: pending checks are superseded by apply_grobid_references at the start of a
    # (re-)parse — not here, or the grobid-side checks recorded moments earlier in the same
    # parse would be wiped.
    if not s2_refs:
        return stats

    edges = (
        (
            await session.execute(
                select(Citation)
                .where(Citation.citing_id == citing.id)
                .order_by(Citation.created_at, Citation.id)
            )
        )
        .scalars()
        .all()
    )
    edges_all = list(edges)
    raw_edges = [e for e in edges if e.cited_id is None]
    linked_by_cited = {e.cited_id: e for e in edges if e.cited_id is not None}
    cited_papers = (
        {
            p.id: p
            for p in (
                await session.execute(
                    select(Paper).where(
                        Paper.id.in_([e.cited_id for e in edges if e.cited_id is not None])
                    )
                )
            )
            .scalars()
            .all()
        }
        if any(e.cited_id is not None for e in edges)
        else {}
    )
    mentions_by_key: dict[str, list[Any]] = {}
    for mention in doc.mentions:
        mentions_by_key.setdefault(mention.reference_key, []).append(mention)
    grobid_by_key = {item.key: item for item in plan.grobid}
    pair_targets: dict[str, Citation] = {}

    for item in plan.s2:
        ref = item.ref
        pair = item.pair
        grobid_item = grobid_by_key.get(pair.grobid_key) if pair is not None else None
        if grobid_item is not None and grobid_item.drop:
            # the GROBID entry this S2 entry would pair with is a dropped artifact: the S2
            # entry is treated as unpaired
            pair = None
            if ref.ids.is_empty():
                item.drop = True
            elif item.check is None and s2_title_is_short_or_venue_like(ref.title):
                item.check = ReferenceCheckKind.LINK_CHECK
        # --- drop: an unpaired id-less S2 entry of a parsed paper ---------------------
        if item.drop:
            text = ref.raw or _compose_raw(ref)
            for edge in list(raw_edges):
                # an edge that also carries a GROBID reference is not noise — keep it
                if GROBID_SOURCE in (edge.sources or []):
                    continue
                if SourceName.S2.value in (edge.sources or []) and _edge_text_matches(
                    edge, text, ref.title
                ):
                    await session.delete(edge)
                    raw_edges.remove(edge)
                    if edge.id not in created_edge_ids(session):
                        stats.noise_dropped += 1  # net change only
            continue
        # --- pending check -------------------------------------------------------------
        if item.check is not None:
            stub_view: dict[str, Any] | None = None
            check_citation_id: UUID | None = None
            if not ref.ids.is_empty():
                stub = await _find_stub(session, sanitize_external_ids(ref.ids))
                if stub is not None:
                    stub_view = {
                        "title": stub.title,
                        "authors": [],
                        "year": stub.year,
                        "venue": stub.venue,
                        "url": None,
                        "ids": {
                            k: v
                            for k, v in {
                                "doi": stub.doi,
                                "arxiv": stub.arxiv_id,
                                "s2": stub.s2_id,
                                "pmid": stub.pmid,
                                "pmcid": stub.pmcid,
                            }.items()
                            if v
                        },
                        "raw": None,
                        "source": "s2",
                    }
                    linked_edge = linked_by_cited.get(stub.id)
                    if linked_edge is not None:
                        check_citation_id = linked_edge.id
            # the production payload builder (shared with the eval devtool): a link_check gets
            # the best written reference(s) of this paper as its reference side
            payloads = s2_check_payloads(plan, doc, item, stub_view=stub_view)
            reference_json = payloads.reference_json
            if check_citation_id is None and pair is not None:
                grobid_item = grobid_by_key.get(pair.grobid_key)
                if grobid_item is not None:
                    # no linked edge: the check is about the GROBID side's raw edge
                    raw_edge = _find_grobid_edge(
                        grobid_item.ref, raw_edges, linked_by_cited, cited_papers
                    )
                    check_citation_id = raw_edge.id if raw_edge is not None else None
            row = await record_check(
                session,
                citing_id=citing.id,
                item_key=item_key_for_s2(item.index, ref),
                kind=item.check,
                reference_json=reference_json,
                candidate_json=payloads.candidate_json,
                citation_id=check_citation_id,
            )
            if is_change(row):
                stats.checks_recorded += 1
            if (
                row is None
                and item.check is ReferenceCheckKind.LINK_CHECK
                and check_citation_id is not None
            ):
                # R6 review decision: beyond MAX_PENDING_CHECKS_PER_PAPER a LINK_CHECK item
                # must not stay linked silently - leave the edge unlinked (raw, title shown)
                # and log a warning with the pending count
                pending_count = (
                    await session.execute(
                        select(func.count())
                        .select_from(ReferenceCheck)
                        .where(
                            ReferenceCheck.citing_id == citing.id,
                            ReferenceCheck.state == "pending",
                        )
                    )
                ).scalar_one()
                logger.warning(
                    "reconcile: paper %s has %d pending reference checks (cap %d reached); "
                    "LINK_CHECK item %s left unlinked without a pending check",
                    citing.id,
                    pending_count,
                    MAX_PENDING_CHECKS_PER_PAPER,
                    item.key,
                )
                overflow_edge = next((e for e in edges_all if e.id == check_citation_id), None)
                if overflow_edge is not None and overflow_edge.cited_id is not None:
                    overflow_edge.cited_id = None
                    if reference_json.get("title") and overflow_edge.raw_title is None:
                        overflow_edge.raw_title = reference_json["title"]
                    if reference_json.get("url") and overflow_edge.raw_url is None:
                        overflow_edge.raw_url = reference_json["url"]
                    if overflow_edge.raw_reference is None and reference_json.get("raw"):
                        overflow_edge.raw_reference = reference_json["raw"]
            # a mismatch pair shares the GROBID reference with its agreeing S2 siblings: the
            # linked edge joins the pair's single target edge (or becomes it)
            if pair is not None and check_citation_id is not None:
                target = pair_targets.get(pair.grobid_key)
                check_edge: Citation | None = None
                if check_citation_id in linked_by_cited:
                    check_edge = linked_by_cited[check_citation_id]
                else:
                    check_edge = next((e for e in edges_all if e.id == check_citation_id), None)
                if (
                    target is not None
                    and check_edge is not None
                    and check_edge.id != target.id
                    and (check_edge.cited_id is None or check_edge.cited_id == target.cited_id)
                ):
                    await _merge_edge_rows(session, check_edge, target, citing_id=citing.id)
                    if check_edge.cited_id is None:
                        raw_edges.remove(check_edge)
                    else:
                        linked_by_cited.pop(check_edge.cited_id, None)
                    await session.delete(check_edge)
                    if check_edge.id not in created_edge_ids(session):
                        stats.duplicate_edges_merged += 1  # net change only
                # NOTE: a mismatch/check edge never claims the pair's target slot — an
                # agreeing S2 sibling of the same GROBID reference must not fold its (correct)
                # linked edge into the mismatch's different-work edge
            continue
        # --- paired, agrees --------------------------------------------------------------
        if pair is not None:
            grobid_item = grobid_by_key.get(pair.grobid_key)
            if ref.ids.is_empty():
                # Id-less duplicate of a GROBID entry: no separate edge. Delete the S2 raw
                # row, folding its contexts into the GROBID side's edge.
                text = ref.raw or _compose_raw(ref)
                target = (
                    _find_grobid_edge(grobid_item.ref, raw_edges, linked_by_cited, cited_papers)
                    if grobid_item is not None
                    else None
                )
                for edge in list(raw_edges):
                    if SourceName.S2.value in (edge.sources or []) and _edge_text_matches(
                        edge, text, ref.title
                    ):
                        if GROBID_SOURCE in (edge.sources or []):
                            # the GROBID reference already merged onto this row: one edge,
                            # kept — not a change on re-runs
                            continue
                        if target is not None and target.id != edge.id:
                            # a separate raw edge for the same reference: fold it into the
                            # GROBID side's edge and delete it — never two edges
                            linked_title = (
                                cited_papers[target.cited_id].title
                                if target.cited_id in cited_papers
                                else None
                            )
                            _merge_edge_into(edge, target, linked_title=linked_title)
                        await session.delete(edge)
                        raw_edges.remove(edge)
                        if edge.id not in created_edge_ids(session):
                            stats.merged_into_grobid += 1  # net change only
                continue
            # Id-ful pair: ONE edge = S2's link + GROBID's raw fields and contexts. Several S2
            # entries may share the pair (S2 lists the same work more than once).
            #
            # Live-data safety (R6 rehearsal): a GROBID reference that already has its OWN
            # linked edge from a previous parse owns that edge - it is the canonical edge for
            # the written reference and is never merged away or deleted. Edges are folded in
            # only when they are raw (unresolved) or point at the SAME cited paper; two linked
            # edges pointing at different papers are both kept (a pending check decides).
            grobid_edge: Citation | None = None
            if grobid_item is not None and not grobid_item.drop:
                grobid_edge = _find_grobid_edge(
                    grobid_item.ref, raw_edges, linked_by_cited, cited_papers
                )
            target = pair_targets.get(pair.grobid_key)
            if target is not None:
                target_edge = target
                if (
                    grobid_item is not None
                    and not grobid_item.drop
                    and pair.agree
                    and target_edge.cited_id is not None
                ):
                    # the pair's GROBID fields belong on the target edge (filled where NULL)
                    fill_raw_reference_fields(target_edge, grobid_item.ref)
                    if target_edge.raw_reference is None and grobid_item.ref.raw:
                        target_edge.raw_reference = grobid_item.ref.raw
                sanitized = sanitize_external_ids(ref.ids)
                if not sanitized.is_empty():
                    other_stub = await _find_stub(session, sanitized)
                    if other_stub is not None and other_stub.id != target_edge.cited_id:
                        other_edge = linked_by_cited.get(other_stub.id)
                        if (
                            other_edge is not None
                            and other_edge.id != target_edge.id
                            and (
                                other_edge.cited_id is None
                                or await _sibling_foldable(
                                    session, other_edge, other_stub, citing_id=citing.id
                                )
                            )
                        ):
                            # a raw sibling always folds in; a linked sibling to another stub
                            # folds only when that stub is a deletable duplicate (a protected
                            # stub keeps its link - never delete a correct link)
                            await _merge_edge_rows(
                                session, other_edge, target_edge, citing_id=citing.id
                            )
                            if other_edge.cited_id is None:
                                raw_edges.remove(other_edge)
                            else:
                                linked_by_cited.pop(other_edge.cited_id, None)
                            await session.delete(other_edge)
                            if other_edge.id not in created_edge_ids(session):
                                stats.duplicate_edges_merged += 1  # net change only
                if grobid_edge is not None and grobid_edge.id != target_edge.id:
                    grobid_stub = (
                        cited_papers.get(grobid_edge.cited_id)
                        if grobid_edge.cited_id in cited_papers
                        else None
                    )
                    if grobid_edge.cited_id is None or await _sibling_foldable(
                        session,
                        grobid_edge,
                        grobid_stub,
                        citing_id=citing.id,
                        target_cited_id=target_edge.cited_id,
                        ref_title=grobid_item.ref.title if grobid_item else None,
                    ):
                        await _merge_edge_rows(
                            session, grobid_edge, target_edge, citing_id=citing.id
                        )
                        if grobid_edge.cited_id is None:
                            raw_edges.remove(grobid_edge)
                        else:
                            linked_by_cited.pop(grobid_edge.cited_id, None)
                        await session.delete(grobid_edge)
                        if grobid_edge.id not in created_edge_ids(session):
                            stats.duplicate_edges_merged += 1  # net change only
                continue
            # no target yet: use this S2 entry's stub edge (create the stub only now - not when
            # the GROBID reference already owns a linked edge)
            sanitized = sanitize_external_ids(ref.ids)
            stub = None
            if not sanitized.is_empty():
                source_paper = SourcePaper(
                    source=SourceName.S2,
                    ids=sanitized,
                    title=ref.title,
                    authors=[SourceAuthor(name=n) for n in ref.authors],
                    year=ref.year,
                )
                stub = await find_existing(session, source_paper)
                if stub is None:
                    result = await upsert_paper(session, source_paper, discovered_from=citing.id)
                    stub = result.paper
                    if result.created:
                        stub.min_depth = depth + 1
            if stub is None or stub.id == citing.id:
                continue
            pair_edge = linked_by_cited.get(stub.id)
            if pair_edge is None:
                pair_edge = Citation(
                    citing_id=citing.id,
                    cited_id=stub.id,
                    raw_reference=ref.raw,
                    sources=[SourceName.S2.value],
                    contexts=[],
                )
                session.add(pair_edge)
                await session.flush()
                created_edge_ids(session).add(pair_edge.id)
                linked_by_cited[stub.id] = pair_edge
            pair_targets[pair.grobid_key] = pair_edge
            if grobid_item is not None and not grobid_item.drop:
                cited_paper = (
                    cited_papers.get(pair_edge.cited_id)
                    if pair_edge.cited_id and pair_edge.cited_id in cited_papers
                    else (stub if pair_edge.cited_id == stub.id else None)
                )
                # an agreeing pair is one written reference: its GROBID fields belong on the
                # edge (the S2 link + the reference as written) - fill them as written, now, so
                # a re-run finds them already set. Wrong pairs must not form (pairing rules),
                # so nothing is blanked here.
                if (
                    pair_edge.cited_id is None
                    or pair.agree
                    or _edge_matches_ref(cited_paper, grobid_item.ref)
                ):
                    fill_raw_reference_fields(pair_edge, grobid_item.ref)
                    pair_edge.raw_reference = pair_edge.raw_reference or grobid_item.ref.raw
                    _add_grobid(pair_edge, mentions_by_key.get(grobid_item.key, []))
                if grobid_edge is not None and grobid_edge.id != pair_edge.id:
                    # a separate edge for the same GROBID reference folds into this one: a raw
                    # edge always, a linked edge only when its stub is a deletable duplicate
                    grobid_stub = (
                        cited_papers.get(grobid_edge.cited_id)
                        if grobid_edge.cited_id in cited_papers
                        else None
                    )
                    if grobid_edge.cited_id is None or await _sibling_foldable(
                        session,
                        grobid_edge,
                        grobid_stub,
                        citing_id=citing.id,
                        target_cited_id=pair_edge.cited_id,
                        ref_title=grobid_item.ref.title if grobid_item else None,
                    ):
                        await _merge_edge_rows(session, grobid_edge, pair_edge, citing_id=citing.id)
                        if grobid_edge.cited_id is None:
                            raw_edges.remove(grobid_edge)
                        else:
                            linked_by_cited.pop(grobid_edge.cited_id, None)
                        await session.delete(grobid_edge)
                        if grobid_edge.id not in created_edge_ids(session):
                            stats.duplicate_edges_merged += 1  # net change only
    await session.flush()
    return stats


def _edge_matches_ref(paper: Paper | None, ref: ParsedReference) -> bool:
    """Whether a linked edge's cited paper really is the reference's work: an identifier
    matches, or the cited title is essentially the reference's title. Used to decide whether
    GROBID's raw fields may be attached to the edge (never onto a different work's edge)."""
    if paper is None:
        return False
    if ref.doi and paper.doi and paper.doi.lower() == ref.doi.lower():
        return True
    if ref.arxiv_id and paper.arxiv_id == ref.arxiv_id:
        return True
    if ref.pmid and paper.pmid == ref.pmid:
        return True
    if ref.title and paper.title:
        from paperz.pipeline.references import titles_equivalent

        return titles_equivalent(ref.title, paper.title)
    return False


def _same_work(a: Paper, b: Paper) -> bool:
    """Whether two papers are the same work: a shared identifier (a DOI-form arXiv id counts
    too) or an essentially equal / very similar title."""
    from paperz.pipeline.references import title_similarity, titles_equivalent

    if a.doi and a.doi == b.doi:
        return True
    if a.arxiv_id and a.arxiv_id == b.arxiv_id:
        return True
    if a.s2_id and a.s2_id == b.s2_id:
        return True
    if a.doi and b.arxiv_id and a.doi.endswith("/arxiv." + b.arxiv_id):
        return True
    if b.doi and a.arxiv_id and b.doi.endswith("/arxiv." + a.arxiv_id):
        return True
    return bool(
        a.title
        and b.title
        and (titles_equivalent(a.title, b.title) or title_similarity(a.title, b.title) >= 0.5)
    )


async def _sibling_foldable(
    session: AsyncSession,
    edge: Citation,
    stub: Paper | None,
    *,
    citing_id: UUID,
    target_cited_id: UUID | None = None,
    ref_title: str | None = None,
) -> bool:
    """Whether a sibling edge of the pair may fold into the pair's target edge (and be deleted).

    A raw (unresolved) sibling always folds. A LINKED sibling to another stub folds only when
    (a) that stub is a deletable duplicate (the stub-deletion rule fires with the sibling
    excluded - a protected stub keeps its link) AND (b) fix3 policy: the two cited papers are
    the SAME work - a link is never removed because of a merge with a different work; a
    duplicate edge is always preferable to a wrong merge."""
    if edge.cited_id is None:
        return True
    if stub is None:
        return False
    if target_cited_id is not None and stub.id != target_cited_id:
        target_paper = await session.get(Paper, target_cited_id)
        same = target_paper is not None and _same_work(stub, target_paper)
        if not same and ref_title and target_paper is not None:
            # one stub may carry the venue boilerplate as its title while the other carries
            # the real title - same work when either matches the reference's own title
            from paperz.pipeline.references import titles_equivalent

            same = bool(stub.title and titles_equivalent(ref_title, stub.title)) or bool(
                target_paper.title and titles_equivalent(ref_title, target_paper.title)
            )
        if not same:
            return False
    from paperz.references.apply import maybe_delete_stub

    return await maybe_delete_stub(
        session, stub.id, citing_id=citing_id, exclude_edge_ids=[edge.id]
    )


async def _merge_edge_rows(
    session: AsyncSession, source: Citation, target: Citation, *, citing_id: UUID
) -> None:
    """Fold ``source`` (a duplicate edge of the same written reference) into ``target``:
    contexts unioned by sentence, sources unioned, raw fields filled where NULL, and the
    source's classification rows moved (human rows included — never lost). If ``source`` was
    linked to a different stub, that stub goes through the deletion rule afterwards."""
    from paperz.models.analysis import CitationClassification
    from paperz.references.apply import maybe_delete_stub

    linked_title: str | None = None
    if target.cited_id is not None:
        target_paper = await session.get(Paper, target.cited_id)
        linked_title = target_paper.title if target_paper is not None else None
    _merge_edge_into(source, target, linked_title=linked_title)
    rows = (
        (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == source.id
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
                    CitationClassification.citation_id == target.id
                )
            )
        )
        .scalars()
        .all()
    }
    for row in rows:
        if (row.citation_type_id, row.source) in existing:
            continue
        row.citation_id = target.id
    # pending checks that pointed at the absorbed edge now point at the surviving one (the
    # pointer stays stable across re-runs, when the raw edge is re-created and re-merged)
    await session.execute(
        update(ReferenceCheck)
        .where(
            ReferenceCheck.citation_id == source.id,
            ReferenceCheck.state == "pending",
        )
        .values(citation_id=target.id)
    )
    await session.flush()
    if source.cited_id is not None and source.cited_id != target.cited_id:
        # the absorbed edge is excluded from the "other citing edge" count (the caller
        # deletes it right after this call, possibly not flushed yet)
        await maybe_delete_stub(
            session, source.cited_id, citing_id=citing_id, exclude_edge_ids=[source.id]
        )


def _add_grobid(edge: Citation, mentions: list[Any]) -> None:
    elements = context_elements(edge.contexts)
    merge_mentions(elements, mentions)
    edge.contexts = elements
    edge.sources = sorted(set(edge.sources or []) | {GROBID_SOURCE})


def _merge_edge_into(
    source: Citation, target: Citation, *, linked_title: str | None = None
) -> None:
    """Fold ``source`` (a duplicate raw edge) into ``target``: contexts unioned by sentence,
    sources unioned, raw fields filled where NULL. Classifications are moved by the caller's
    delete cascade protection in apply.py; here the rows move with ``citation_id``.

    When ``target`` is a linked edge (``linked_title`` given), the source's ``raw_title`` is
    copied only when it is essentially that linked paper's title — a different work's title
    (a table caption that inherited the reference's DOI, a venue boilerplate) must never land
    on the linked edge."""
    elements = context_elements(target.contexts)
    seen = {e["sentence"] for e in elements if isinstance(e.get("sentence"), str)}
    for element in context_elements(source.contexts):
        if isinstance(element.get("sentence"), str) and element["sentence"] not in seen:
            seen.add(element["sentence"])
            elements.append(element)
    target.contexts = elements
    target.sources = sorted(set(target.sources or []) | set(source.sources or []))
    if target.raw_reference is None:
        target.raw_reference = source.raw_reference
    from paperz.pipeline.references import titles_equivalent

    for column in ("raw_title", "raw_year", "raw_authors", "raw_venue", "raw_url"):
        if getattr(target, column) is not None:
            continue
        value = getattr(source, column)
        # never copy an empty title string, and never a title of a different work onto a linked
        # edge (unknown linked title -> skip too: the linked paper's title is the display title)
        if column == "raw_title" and (
            not value
            or (
                target.cited_id is not None
                and (not linked_title or not titles_equivalent(value, linked_title))
            )
        ):
            continue
        setattr(target, column, value)


def _find_grobid_edge(
    ref: ParsedReference,
    raw_edges: list[Citation],
    linked_by_cited: Mapping[UUID, Citation],
    cited_papers: Mapping[UUID, Paper],
) -> Citation | None:
    """The edge a GROBID reference landed on: a linked edge whose cited paper carries the
    reference's identifier, else the raw edge whose text is the reference's raw string."""
    if ref.doi:
        for paper in cited_papers.values():
            if paper.doi and paper.doi.lower() == ref.doi.lower():
                edge = linked_by_cited.get(paper.id)
                if edge is not None:
                    return edge
    if ref.arxiv_id:
        for paper in cited_papers.values():
            if paper.arxiv_id == ref.arxiv_id:
                edge = linked_by_cited.get(paper.id)
                if edge is not None:
                    return edge
    raw_text = ref.raw or synthesize_raw_reference(ref)
    if raw_text:
        for edge in raw_edges:
            if edge.raw_reference == raw_text:
                return edge
    if ref.title:
        wanted = canonical_title(ref.title)
        if len(wanted) >= 8:
            for edge in raw_edges:
                hay = canonical_title(edge.raw_reference or "")
                if len(hay) >= 8 and (wanted in hay or hay in wanted):
                    return edge
    return None
