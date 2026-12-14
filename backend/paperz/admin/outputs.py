"""Read-side services for analysis outputs (design §4.2-§4.4).

The API routes (``paperz.api.papers`` / ``citations`` / ``graph``) use these to render
``paper_classifications``, ``citation_classifications``, ``summaries`` and ``paper_sections``.
Writers: the ``analyze`` and ``parse`` steps, and the API's human overrides. All functions run in
the caller's transaction and batch their queries (no per-row N+1).

Effective values (design §3): the ``human`` row wins over the ``llm`` row when both exist; the
LLM answer stays available as ``llm_suggestion``. ``primary_type`` on list items is resolved the
same way, in one query for the whole page.

Library scoping (sprint 6, library model): references (``papers.in_library = false``) never
carry analysis outputs on read — :func:`attach_primary_types` leaves ``primary_type`` unset for
them, and :func:`library_citing_counts` counts only library citers. The stored rows stay in the
database, hidden.
"""

import json
from collections.abc import Iterable, Sequence
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.staleness import output_staleness, parse_prompt_version
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, PaperStatus, SectionKind, SourceName
from paperz.contracts.pipeline import PIPELINE_ORDER, StepName
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperSection,
    PaperType,
    Summary,
)
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.queue.service import OPEN_STATES, authors_by_paper, list_item
from paperz.schemas.analysis import (
    AnalysisOutputChange,
    AnalysisOutputName,
    AnalysisOutputOut,
    AnalysisStatus,
    PaperClassificationOut,
    SectionOut,
    SummaryFieldOut,
    SummaryOut,
    TypeRef,
    TypeSuggestion,
)
from paperz.schemas.citations import CitationContext, CitationTypeAssignment
from paperz.schemas.papers import (
    CitationEdge,
    CitationTargetKind,
    PaperListItem,
)


def source_names(raw: list[str] | None) -> list[SourceName]:
    """Parse a ``citations.sources`` text[] into ``SourceName`` values, skipping unknown labels
    in old rows instead of failing the response."""
    names: list[SourceName] = []
    for value in raw or []:
        try:
            names.append(SourceName(value))
        except ValueError:
            continue
    return names


def _type_ref(paper_type: PaperType) -> TypeRef:
    return TypeRef(key=paper_type.key, name=paper_type.name)


async def type_rows_by_id(session: AsyncSession, type_ids: Iterable[UUID]) -> dict[UUID, Any]:
    """``{id: row}`` for the given ``paper_types`` / ``citation_types`` ids (one query)."""
    ids = list(dict.fromkeys(type_ids))
    if not ids:
        return {}
    out: dict[UUID, Any] = {}
    paper_type_rows = (
        (await session.execute(select(PaperType).where(PaperType.id.in_(ids)))).scalars().all()
    )
    for paper_type_row in paper_type_rows:
        out[paper_type_row.id] = paper_type_row
    citation_type_rows = (
        (await session.execute(select(CitationType).where(CitationType.id.in_(ids))))
        .scalars()
        .all()
    )
    for citation_type_row in citation_type_rows:
        out[citation_type_row.id] = citation_type_row
    return out


async def classifications_by_paper(
    session: AsyncSession, paper_ids: list[UUID]
) -> dict[UUID, dict[ClassificationSource, PaperClassification]]:
    """``{paper_id: {source: row}}`` for the given papers (one query)."""
    if not paper_ids:
        return {}
    rows = (
        (
            await session.execute(
                select(PaperClassification).where(PaperClassification.paper_id.in_(paper_ids))
            )
        )
        .scalars()
        .all()
    )
    out: dict[UUID, dict[ClassificationSource, PaperClassification]] = {}
    for row in rows:
        out.setdefault(row.paper_id, {})[row.source] = row
    return out


async def primary_type_refs(
    session: AsyncSession, paper_ids: list[UUID]
) -> dict[UUID, TypeRef | None]:
    """The effective primary type (``TypeRef``) of each paper, or ``None`` when unclassified —
    one query for classifications plus one for the type rows, no N+1 (the library list shows
    ``primary_type``)."""
    by_paper = await classifications_by_paper(session, paper_ids)
    primary_ids = [
        rows[ClassificationSource.HUMAN].primary_type_id
        if ClassificationSource.HUMAN in rows
        else rows[ClassificationSource.LLM].primary_type_id
        for rows in by_paper.values()
        if rows
    ]
    types = await type_rows_by_id(session, primary_ids)
    out: dict[UUID, TypeRef | None] = {}
    for paper_id, rows in by_paper.items():
        effective = rows.get(ClassificationSource.HUMAN) or rows.get(ClassificationSource.LLM)
        if effective is None:
            continue
        paper_type = types.get(effective.primary_type_id)
        out[paper_id] = _type_ref(paper_type) if paper_type is not None else None
    return out


async def attach_primary_types(
    session: AsyncSession, items: list[PaperListItem]
) -> list[PaperListItem]:
    """Set ``primary_type`` on each list item in place (batched); returns ``items``.

    Reference items (``in_library = false``) never carry a type: their stored classification
    rows (from before the paper left the library) stay in the database but are hidden, like every
    other analysis output of a reference."""
    refs = await primary_type_refs(session, [item.id for item in items])
    for item in items:
        item.primary_type = refs.get(item.id) if item.in_library else None
    return items


async def library_citing_counts(session: AsyncSession, paper_ids: list[UUID]) -> dict[UUID, int]:
    """How many **library** papers cite each of ``paper_ids`` (``citations.cited_id`` rows whose
    ``citing_id`` is a library paper), in one query — the ``citing_count`` of list items and the
    graph's ``in_library_citations``. References never count as citers."""
    if not paper_ids:
        return {}
    rows = await session.execute(
        select(Citation.cited_id, func.count())
        .join(Paper, Paper.id == Citation.citing_id)
        .where(Citation.cited_id.in_(paper_ids), Paper.in_library.is_(True))
        .group_by(Citation.cited_id)
    )
    # ``IN`` never matches NULL cited_id rows, so every key is a real paper id.
    return {cast("UUID", cited_id): int(count) for cited_id, count in rows.all()}


async def classification_out(
    session: AsyncSession, paper_id: UUID
) -> PaperClassificationOut | None:
    """The paper's effective classification as the API renders it: the ``human`` row when present
    (with the stored LLM answer as ``llm_suggestion``), else the ``llm`` row; ``None`` when the
    paper has no classification row at all."""
    by_source = await classifications_by_paper(session, [paper_id])
    rows = by_source.get(paper_id)
    if not rows:
        return None
    effective = rows.get(ClassificationSource.HUMAN) or rows.get(ClassificationSource.LLM)
    llm_row = rows.get(ClassificationSource.LLM)
    assert effective is not None
    type_ids = [effective.primary_type_id, *effective.secondary_type_ids]
    if llm_row is not None:
        type_ids.extend([llm_row.primary_type_id, *llm_row.secondary_type_ids])
    types = await type_rows_by_id(session, type_ids)

    def refs_for(row: PaperClassification) -> tuple[TypeRef | None, list[TypeRef]]:
        primary = types.get(row.primary_type_id)
        secondary = [types[t] for t in row.secondary_type_ids if t in types]
        return (
            _type_ref(primary) if primary is not None else None,
            [_type_ref(t) for t in secondary if t is not None],
        )

    primary, secondary = refs_for(effective)
    if primary is None:
        return None  # dangling FK cannot happen (RESTRICT); guard anyway
    confidence = effective.confidence
    if confidence is None:
        # Human overrides default to full confidence; LLM rows always carry one.
        confidence = 1.0 if effective.source is ClassificationSource.HUMAN else 0.0
    suggestion: TypeSuggestion | None = None
    if effective.source is ClassificationSource.HUMAN and llm_row is not None:
        llm_primary, llm_secondary = refs_for(llm_row)
        if llm_primary is not None:
            suggestion = TypeSuggestion(primary=llm_primary, secondary=llm_secondary)
    return PaperClassificationOut(
        primary=primary,
        secondary=secondary,
        confidence=confidence,
        rationale=effective.rationale,
        source=effective.source,
        stale=effective.stale,
        llm_suggestion=suggestion,
        model=effective.model,
        prompt_version=parse_prompt_version(effective.prompt_version),
        updated_at=effective.updated_at,
    )


def _render_value(value: Any) -> str | None:
    """Render a ``summaries.content`` value for ``SummaryFieldOut.value``: strings as-is,
    ``None`` as not reported, anything else as compact JSON."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


async def summary_out(session: AsyncSession, paper_id: UUID) -> SummaryOut | None:
    """The paper's latest summary (highest ``version``) rendered with the primary type's
    ``summary_schema`` field order/labels (design §6.5). Fields of ``content`` that are not in
    the schema (the secondary types' ``secondary_fields``) are appended after the schema fields,
    in content order. ``None`` when the paper has no summary."""
    row = (
        await session.execute(
            select(Summary)
            .where(Summary.paper_id == paper_id)
            .order_by(Summary.version.desc(), Summary.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    paper_type = await session.get(PaperType, row.primary_type_id)
    schema = (paper_type.summary_schema if paper_type is not None else None) or {}
    properties = schema.get("properties") or {}
    content = row.content or {}
    fields: list[SummaryFieldOut] = []
    for key, spec in properties.items():
        spec = spec if isinstance(spec, dict) else {}
        fields.append(
            SummaryFieldOut(
                key=key,
                label=str(spec.get("title") or key),
                description=spec.get("description")
                if isinstance(spec.get("description"), str)
                else None,
                type=str(spec.get("type") or "string"),
                value=_render_value(content.get(key)),
            )
        )
    for key, value in content.items():
        if key in properties or key == "contributions":
            continue
        fields.append(
            SummaryFieldOut(key=key, label=key, type="string", value=_render_value(value))
        )
    contributions = content.get("contributions")
    return SummaryOut(
        type_key=paper_type.key if paper_type is not None else "",
        type_version=row.paper_type_version
        if row.paper_type_version is not None
        else (paper_type.version if paper_type is not None else 1),
        fields=fields,
        tldr=row.tldr,
        contributions=[str(c) for c in contributions] if isinstance(contributions, list) else [],
        model=row.model,
        prompt_version=parse_prompt_version(row.prompt_version),
        version=row.version,
        stale=row.stale,
        created_at=row.created_at,
    )


async def sections_out(session: AsyncSession, paper_id: UUID) -> list[SectionOut]:
    """The paper's section outline (``paper_sections``, document order)."""
    rows = (
        (
            await session.execute(
                select(PaperSection)
                .where(PaperSection.paper_id == paper_id)
                .order_by(PaperSection.ordinal, PaperSection.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        SectionOut(
            ordinal=row.ordinal,
            kind=row.kind,
            heading=row.heading,
            page_from=row.page_from,
            page_to=row.page_to,
        )
        for row in rows
    ]


#: The API name of each analyze sub-step's per-output staleness entry.
_OUTPUT_NAMES: dict[AnalysisSubstepName, AnalysisOutputName] = {
    AnalysisSubstepName.CLASSIFY_TYPE: AnalysisOutputName.TYPE,
    AnalysisSubstepName.SUMMARIZE: AnalysisOutputName.SUMMARY,
    AnalysisSubstepName.LABEL: AnalysisOutputName.LABELS,
    AnalysisSubstepName.CHECK_REFERENCES: AnalysisOutputName.REFERENCE_CHECKS,
    AnalysisSubstepName.CLASSIFY_CITATIONS: AnalysisOutputName.CITATION_TYPES,
    AnalysisSubstepName.EXTRACT_ARTIFACTS: AnalysisOutputName.ARTIFACTS,
    AnalysisSubstepName.EMBED: AnalysisOutputName.EMBEDDINGS,
}


async def analysis_outputs_out(session: AsyncSession, paper_id: UUID) -> list[AnalysisOutputOut]:
    """The paper's per-output analysis staleness as the API renders it: one entry per
    ``analyze`` sub-step, computed by the shared rule in
    :func:`paperz.admin.staleness.output_staleness` — the same comparisons the sub-steps'
    ``is_current`` make — so each marker says exactly what a re-run of the ``analyze`` step
    would redo (current outputs are skipped automatically)."""
    states = await output_staleness(session, paper_id)
    return [
        AnalysisOutputOut(
            name=_OUTPUT_NAMES[state.substep],
            exists=state.exists,
            stale=state.exists and not state.current,
            changed=[AnalysisOutputChange(change.value) for change in state.changed],
            reason=state.reason,
        )
        for state in states
    ]


async def analysis_status(session: AsyncSession, paper: Paper) -> AnalysisStatus:
    """Derived analysis lifecycle of a paper:

    - ``running``: an open queue item is in the ``analyze`` step (or the paper is ``analyzing``);
    - ``failed``: the paper is ``failed`` and ``analyze`` never completed
      (``last_completed_step`` before ``analyze``) — the last analyze run failed terminally;
    - ``not_started``: no analysis output exists (no ``llm`` classification row, no summary;
      a human-only override is not an analysis output);
    - ``stale``: outputs exist but at least one LLM output is marked stale;
    - ``done``: outputs exist and none is stale.
    """
    item = (
        await session.execute(
            select(QueueItem).where(
                QueueItem.paper_id == paper.id, QueueItem.state.in_(OPEN_STATES)
            )
        )
    ).scalar_one_or_none()
    if item is not None and (
        item.current_step == StepName.ANALYZE or paper.status == PaperStatus.ANALYZING
    ):
        return AnalysisStatus.RUNNING
    if paper.status == PaperStatus.FAILED and (
        paper.last_completed_step is None
        or PIPELINE_ORDER.index(paper.last_completed_step) < PIPELINE_ORDER.index(StepName.ANALYZE)
    ):
        return AnalysisStatus.FAILED
    by_source = await classifications_by_paper(session, [paper.id])
    rows = by_source.get(paper.id, {})
    has_llm_classification = ClassificationSource.LLM in rows
    llm_stale = bool(rows.get(ClassificationSource.LLM) and rows[ClassificationSource.LLM].stale)
    summary = (
        await session.execute(
            select(Summary)
            .where(Summary.paper_id == paper.id)
            .order_by(Summary.version.desc(), Summary.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not has_llm_classification and summary is None:
        return AnalysisStatus.NOT_STARTED
    if llm_stale or (summary is not None and summary.stale):
        return AnalysisStatus.STALE
    return AnalysisStatus.DONE


# ---------------------------------------------------------------------------
# Citation edges
# ---------------------------------------------------------------------------


def _context_details(raw: Any) -> list[CitationContext]:
    """Parse ``citations.contexts`` (jsonb list of ``{"sentence", "section_kind", "page",
    "source"}`` elements, design §4.3) into API contexts. Old rows holding the empty object or
    plain strings yield no details."""
    details: list[CitationContext] = []
    if not isinstance(raw, list):
        return details
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("sentence"), str):
            section_kind = item.get("section_kind")
            try:
                kind = SectionKind(section_kind) if isinstance(section_kind, str) else None
            except ValueError:
                kind = None
            page = item.get("page")
            details.append(
                CitationContext(
                    sentence=item["sentence"],
                    section_kind=kind,
                    page=page if isinstance(page, int) else None,
                )
            )
        elif isinstance(item, str):
            details.append(CitationContext(sentence=item))
    return details


def _context_sentences(raw: Any) -> list[str]:
    """The plain-sentence projection of ``citations.contexts`` (back-compatible ``contexts``
    field)."""
    if not isinstance(raw, list):
        return []
    sentences: list[str] = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("sentence"), str):
            sentences.append(item["sentence"])
        else:
            sentences.append(str(item))
    return sentences


async def edge_classifications(
    session: AsyncSession, citation_ids: list[UUID]
) -> dict[UUID, tuple[list[CitationTypeAssignment], bool, list[CitationTypeAssignment]]]:
    """``{citation_id: (effective types, human_override, llm_suggestion)}`` for the given edges,
    in one query plus one for the type rows.

    Effective types: when the edge has ``human`` rows they replace its types entirely (a human
    override is authoritative); otherwise the ``llm`` rows are effective. The stored LLM rows
    are always returned separately as ``llm_suggestion``. ``human_override`` is true when any
    ``human`` row exists for the edge."""
    if not citation_ids:
        return {}
    rows = (
        (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id.in_(citation_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    type_rows = await type_rows_by_id(session, [row.citation_type_id for row in rows])
    by_citation: dict[UUID, dict[UUID, dict[ClassificationSource, CitationClassification]]] = {}
    for row in rows:
        by_citation.setdefault(row.citation_id, {}).setdefault(row.citation_type_id, {})[
            row.source
        ] = row
    out: dict[UUID, tuple[list[CitationTypeAssignment], bool, list[CitationTypeAssignment]]] = {}
    for citation_id, per_type in by_citation.items():
        human_rows = [
            sources[ClassificationSource.HUMAN]
            for sources in per_type.values()
            if ClassificationSource.HUMAN in sources
        ]
        llm_rows = [
            sources[ClassificationSource.LLM]
            for sources in per_type.values()
            if ClassificationSource.LLM in sources
        ]

        def assignment(row: CitationClassification) -> CitationTypeAssignment:
            citation_type = type_rows.get(row.citation_type_id)
            return CitationTypeAssignment(
                key=citation_type.key if citation_type is not None else "",
                confidence=row.confidence
                if row.confidence is not None
                else (1.0 if row.source is ClassificationSource.HUMAN else 0.0),
                rationale=row.rationale,
                source=row.source,
            )

        llm_suggestion = sorted((assignment(r) for r in llm_rows), key=lambda a: a.key)
        if human_rows:
            # A human override replaces the edge's types entirely; the LLM rows stay visible
            # as ``llm_suggestion`` (design §3).
            effective = sorted((assignment(r) for r in human_rows), key=lambda a: a.key)
            human_override = True
        else:
            effective = llm_suggestion
            human_override = False
        out[citation_id] = (effective, human_override, llm_suggestion)
    return out


async def effective_type_keys(
    session: AsyncSession, citation_ids: list[UUID]
) -> dict[UUID, list[str]]:
    """``{citation_id: effective citation-type keys}`` (human wins per type) — the graph
    edges' ``types``."""
    classified = await edge_classifications(session, citation_ids)
    return {cid: [a.key for a in types] for cid, (types, _, _) in classified.items()}


async def edges_out(session: AsyncSession, rows: Sequence[Citation]) -> list[CitationEdge]:
    """Build the API ``CitationEdge`` list for ``citations`` rows (used by
    ``GET /papers/{id}/citations`` and ``PATCH /citations/{id}``), batch-loading papers,
    authors, library-citer counts, primary types and classifications.

    A reference item (a cited paper with ``in_library = false``) carries no analysis outputs:
    ``primary_type`` and label chips stay empty even when rows exist (they are hidden, not
    deleted)."""
    if not rows:
        return []
    paper_ids = {row.citing_id for row in rows}
    for row in rows:
        if row.cited_id is not None:
            paper_ids.add(row.cited_id)
    papers = (await session.execute(select(Paper).where(Paper.id.in_(paper_ids)))).scalars().all()
    by_id = {p.id: p for p in papers}
    authors = await authors_by_paper(session, list(paper_ids))
    counts = await library_citing_counts(session, list(paper_ids))
    items = await attach_primary_types(
        session,
        [list_item(p, authors.get(p.id, []), citing_count=counts.get(p.id, 0)) for p in papers],
    )
    item_by_id = {item.id: item for item in items}
    classifications = await edge_classifications(session, [row.id for row in rows])

    edges: list[CitationEdge] = []
    for row in rows:
        citing = by_id[row.citing_id]
        cited = by_id.get(row.cited_id) if row.cited_id is not None else None
        if cited is None:
            # A raw edge: a web reference when the background job classified it so, else
            # unresolved (pending / no_match / not_searchable / pre-0023 NULL).
            kind = (
                CitationTargetKind.WEB
                if row.search_status == ReferenceSearchStatus.WEB
                else CitationTargetKind.UNRESOLVED
            )
        elif not cited.in_library:
            kind = CitationTargetKind.STUB
        else:
            kind = CitationTargetKind.LIBRARY
        search_pending = cited is None and row.search_status == ReferenceSearchStatus.PENDING
        types, human_override, llm_suggestion = classifications.get(row.id, ([], False, []))
        details = _context_details(row.contexts)
        edges.append(
            CitationEdge(
                id=row.id,
                citing=item_by_id[citing.id],
                cited=item_by_id[cited.id] if cited is not None else None,
                kind=kind,
                search_pending=search_pending,
                raw_reference=row.raw_reference,
                sources=source_names(row.sources),
                contexts=_context_sentences(row.contexts),
                context_details=details,
                types=types,
                human_override=human_override,
                llm_suggestion=llm_suggestion,
            )
        )
    return edges
