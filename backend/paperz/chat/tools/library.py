"""The library tools of the chat (sprint 7, lane C1): the nine tools the harness and the MCP
server both project — ``search_library``, ``get_paper``, ``get_outline``, ``read_paper``,
``get_references``, ``get_citing``, ``get_my_notes``, ``get_my_annotations`` (chat and MCP) and
``propose_note`` (chat only).

Rules they follow (the harness rules documented in ``paperz.contracts.chat``):

- every tool takes the calling user's identity from the context, never from its arguments;
- each handler opens its own short session from ``ctx.sessionmaker`` — and no session is open
  while a model call (the query embedding) runs;
- a library paper is fully readable; a reference (not in the library) gives metadata and abstract
  only — full text, outline and figures answer ``not_in_library``;
- notes and annotations are always the caller's (``ctx.user_id``); the annotations *found by
  search* are the team's shared view, but their authorship is only ever reported as
  ``by_you`` — another user's name never goes to the model;
- every result carries ``evidence`` for the citation check: only results that contain text
  (passages, read slices, citation sentences, annotations) use the text-bearing kinds with the
  pages of the text actually returned; paper records and outlines use ``kind="paper"`` /
  ``kind="outline"``.

Every ``paper`` argument is a citation key (``devlin2019bert``) or a UUID (see
:func:`paperz.chat.tools.common.resolve_tool_paper`); in the paper scope an omitted ``paper``
defaults to the conversation's paper.
"""

import asyncio
import json
import re
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin import outputs as analysis
from paperz.chat.tools.common import (
    error_result,
    not_in_library,
    paper_evidence,
    paper_ref_out,
    resolve_tool_paper,
)
from paperz.contracts.chat import (
    MAX_PROPOSAL_CHARS,
    PASSAGE_MAX_CHARS,
    READ_SLICE_MAX_CHARS,
    SEARCH_DEFAULT_HITS,
    SEARCH_MAX_HITS,
    TOOL_RESULT_MAX_CHARS,
    ChatScope,
    Evidence,
    ProposalMode,
    ToolContext,
    ToolResult,
    ToolSpec,
    ToolSurface,
)
from paperz.contracts.domain import ClassificationSource
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.llm import LlmError
from paperz.contracts.search import (
    MAX_PASSAGES_PER_PAPER,
    MAX_QUERY_CHARS,
    QUERY_EMBEDDING_TIMEOUT_S,
    SearchMode,
    SearchScope,
)
from paperz.labels import service as label_service
from paperz.library import library_predicate
from paperz.library.counts import paper_reference_counts
from paperz.models.analysis import Chunk, CitationClassification, CitationType, PaperSection
from paperz.models.annotations import Annotation
from paperz.models.papers import Citation, Paper
from paperz.models.users import UserPaperState
from paperz.pipeline.reference_resolution import parse_raw_reference
from paperz.pipeline.references import display_authors
from paperz.queue.service import authors_by_paper
from paperz.references.display import display_title
from paperz.search.engine import SearchParams, run_search

__all__ = ["TOOLS"]

#: Edges per page of ``get_references`` / ``get_citing`` (upper bound; the page is filled up to
#: the character budget below and carries a cursor for the rest).
_EDGES_PAGE = 200
#: Annotations per page of ``get_my_annotations``.
_ANNOTATIONS_PAGE = 200
#: Sentences kept per edge (the rest stay in the database).
_MAX_SENTENCES_PER_EDGE = 10
#: Character budget of one paginated page, well under ``TOOL_RESULT_MAX_CHARS`` so the
#: registry's cap never has to shrink a page (which would drop items).
_PAGE_CHAR_BUDGET = TOOL_RESULT_MAX_CHARS - 2000

_PAGES_RE = re.compile(r"^\s*(\d+)\s*(?:[-\u2013\u2014]\s*(\d+))?\s*$")


def _cap_text(text: str, max_chars: int) -> str:
    """Cut ``text`` at ``max_chars`` on a word boundary, with an ellipsis when truncated."""
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return cut.rstrip() + " …"


def _match_offset(text: str, snippet: Any, query: str) -> int:
    """The offset of the best match of the query in ``text``: a matched snippet segment first,
    then a long query word."""
    lowered = text.lower()
    for segment in snippet or []:
        seg_text = getattr(segment, "text", None)
        if getattr(segment, "match", False) and isinstance(seg_text, str) and seg_text.strip():
            index = lowered.find(seg_text.strip().lower()[:24])
            if index >= 0:
                return index
    for word in query.lower().split():
        if len(word) >= 4:
            index = lowered.find(word)
            if index >= 0:
                return index
    return 0


def _passage_window(text: str, snippet: Any, query: str, max_chars: int) -> str:
    """The chunk text around the match, cut to ``max_chars`` (starting at a sentence boundary
    where possible)."""
    if len(text) <= max_chars:
        return text
    offset = _match_offset(text, snippet, query)
    start = max(0, offset - max_chars // 3)
    boundary = text.rfind(". ", 0, start)
    if boundary >= 0 and start - boundary <= max_chars // 3:
        start = boundary + 2  # snap to the sentence start only when it is close
    if start + max_chars > len(text):
        start = max(0, len(text) - max_chars)
    end = min(len(text), start + max_chars)
    if end >= len(text):
        return text[start:]
    return text[start:end].rstrip() + " …"


# --- arguments ------------------------------------------------------------------------------------


class _PaperArg(BaseModel):
    paper: str | None = Field(
        default=None,
        description=(
            'The paper: its citation key (e.g. "devlin2019bert") or its UUID. In a paper '
            "conversation it defaults to that paper; in a library conversation it is required."
        ),
    )


class SearchLibraryArgs(BaseModel):
    query: str = Field(
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        description="What to look for, in your own words (a few keywords work best).",
    )
    paper: str | None = Field(
        default=None,
        description=(
            "Restrict the search to this paper (citation key or UUID). An explicit `paper` "
            "always wins over `scope`."
        ),
    )
    scope: Literal["paper", "library"] | None = Field(
        default=None,
        description=(
            '"paper" searches only the conversation\'s paper (the default in a paper '
            'conversation); "library" searches the whole library (the default otherwise).'
        ),
    )
    limit: int = Field(
        default=SEARCH_DEFAULT_HITS,
        ge=1,
        le=SEARCH_MAX_HITS,
        description="Maximum number of passages to return.",
    )


class GetPaperArgs(_PaperArg):
    pass


class GetOutlineArgs(_PaperArg):
    pass


class ReadPaperArgs(_PaperArg):
    section: str | None = Field(
        default=None,
        description=(
            'Read one section: its number ("3.1") exactly, else its heading '
            "(case-insensitive), else its 0-based ordinal. Omit for the whole paper "
            "(paginated by cursor)."
        ),
    )
    pages: str | None = Field(
        default=None,
        description='Read a page range instead, e.g. "4" or "4-6".',
    )
    cursor: int | None = Field(
        default=None,
        ge=0,
        description="Character offset into the requested text, from a previous call's next_cursor.",
    )


class GetReferencesArgs(_PaperArg):
    type: str | None = Field(
        default=None,
        description=(
            'Only edges whose **effective** citation type is this key, e.g. "uses_method" '
            "(a human override wins over the LLM rows)."
        ),
    )
    cursor: int | None = Field(
        default=None,
        ge=0,
        description="Offset into the edge list, from a previous call's next_cursor.",
    )


class GetCitingArgs(_PaperArg):
    cursor: int | None = Field(
        default=None,
        ge=0,
        description="Offset into the edge list, from a previous call's next_cursor.",
    )


class GetMyNotesArgs(_PaperArg):
    cursor: int | None = Field(
        default=None,
        ge=0,
        description="Character offset into your note, from a previous call's next_cursor.",
    )


class GetMyAnnotationsArgs(_PaperArg):
    cursor: int | None = Field(
        default=None,
        ge=0,
        description="Offset into the annotation list, from a previous call's next_cursor.",
    )


class ProposeNoteArgs(_PaperArg):
    text: str = Field(
        min_length=1,
        max_length=MAX_PROPOSAL_CHARS,
        description="The note text to propose (Markdown).",
    )
    mode: ProposalMode = Field(
        default=ProposalMode.APPEND,
        description='"append" adds to your existing note, "replace" overwrites it.',
    )


# --- handlers -------------------------------------------------------------------------------------


async def _resolve(ctx: ToolContext, session: AsyncSession, ref: str | None) -> Paper | ToolResult:
    return await resolve_tool_paper(
        session, ref, scope=ctx.scope, scope_paper_id=ctx.scope_paper_id
    )


async def _section_headings(session: AsyncSession, chunk_ids: list[UUID]) -> dict[UUID, str | None]:
    """``{chunk_id: its section's heading}`` for the given chunks, in one query."""
    if not chunk_ids:
        return {}
    rows = (
        await session.execute(
            select(Chunk.id, PaperSection.heading)
            .join(PaperSection, PaperSection.id == Chunk.section_id)
            .where(Chunk.id.in_(chunk_ids))
        )
    ).all()
    return {row[0]: row[1] for row in rows}


async def _chunk_texts(session: AsyncSession, chunk_ids: list[UUID]) -> dict[UUID, str]:
    """``{chunk_id: the chunk's full text}`` for the given chunks, in one query."""
    if not chunk_ids:
        return {}
    rows = (
        await session.execute(select(Chunk.id, Chunk.text).where(Chunk.id.in_(chunk_ids)))
    ).all()
    return {row[0]: row[1] for row in rows}


async def _search_library(ctx: ToolContext, args: SearchLibraryArgs) -> ToolResult:
    # Resolve the target paper (if any) in a short session, then close it: no session stays
    # open across the query-embedding model call.
    paper: Paper | None = None
    async with ctx.sessionmaker() as session:
        if args.paper is not None:
            resolved = await _resolve(ctx, session, args.paper)
            if isinstance(resolved, ToolResult):
                return resolved
            paper = resolved
            if not paper.in_library:
                return not_in_library(paper)
        else:
            scope = args.scope or ("paper" if ctx.scope is ChatScope.PAPER else "library")
            if scope == "paper":
                if ctx.scope is ChatScope.PAPER and ctx.scope_paper_id is not None:
                    resolved = await _resolve(ctx, session, None)
                    if isinstance(resolved, ToolResult):
                        return resolved
                    paper = resolved
                    if not paper.in_library:
                        return not_in_library(paper)
                else:
                    return error_result(
                        "invalid_arguments",
                        'scope="paper" needs a paper, but this conversation covers the library',
                        'Pass `paper` explicitly, or use scope="library".',
                        "no paper",
                    )
    # The query embedding is the one synchronous model call: run it with no session open, so
    # the engine's own embed inside run_search is a cache hit.
    mode = SearchMode.HYBRID
    degraded: str | None = None
    try:
        await asyncio.wait_for(ctx.llm.embed([args.query]), timeout=QUERY_EMBEDDING_TIMEOUT_S)
    except (TimeoutError, LlmError, ServiceUnavailable):
        mode = SearchMode.FULLTEXT
        degraded = (
            "semantic part skipped: the query embedding is unavailable; showing full-text results"
        )
    params = SearchParams(
        q=args.query,
        mode=mode,
        scope=SearchScope.LIBRARY,
        limit=args.limit,
        offset=0,
        paper_id=paper.id if paper is not None else None,
        max_passages=SEARCH_MAX_HITS if paper is not None else MAX_PASSAGES_PER_PAPER,
    )
    async with ctx.sessionmaker() as session:
        response = await run_search(session, llm=ctx.llm, params=params)
        chunk_ids = [
            passage.chunk_id
            for result in response.results
            for passage in result.passages
            if passage.chunk_id is not None
        ]
        headings = await _section_headings(session, chunk_ids)
        chunk_texts = await _chunk_texts(session, chunk_ids)
    passages: list[dict[str, Any]] = []
    evidence: list[Evidence] = []
    available = sum(len(result.passages) for result in response.results)
    used = 0
    limit_omitted = 0
    size_omitted = 0
    for result in response.results:
        for passage in result.passages:
            if len(passages) >= args.limit:
                limit_omitted += 1
                continue
            heading = headings.get(passage.chunk_id) if passage.chunk_id else None
            if passage.chunk_id is not None and passage.chunk_id in chunk_texts:
                text = _passage_window(
                    chunk_texts[passage.chunk_id], passage.snippet, args.query, PASSAGE_MAX_CHARS
                )
            else:
                # an annotation hit: the quote (+ note) is the text
                text = _cap_text("".join(seg.text for seg in passage.snippet), PASSAGE_MAX_CHARS)
            entry: dict[str, Any] = {
                "paper_id": str(result.paper.id),
                "citation_key": result.paper.citation_key,
                "title": result.paper.title,
                "kind": passage.kind.value,
                "section": heading,
                "page_from": passage.page_from,
                "page_to": passage.page_to,
                "text": text,
            }
            if passage.kind.value == "annotation":
                # the team's annotations are part of the caller's view, but another user's
                # name never goes to the model
                entry["by_you"] = bool(
                    passage.author is not None and passage.author.id == ctx.user_id
                )
            item_size = len(json.dumps(entry, ensure_ascii=False, default=str))
            if passages and used + item_size > _PAGE_CHAR_BUDGET:
                size_omitted += 1
                continue
            used += item_size
            item_index = len(passages)
            passages.append(entry)
            evidence.append(
                Evidence(
                    paper_id=result.paper.id,
                    citation_key=result.paper.citation_key,
                    page_from=passage.page_from,
                    page_to=passage.page_to,
                    section=heading,
                    kind="passage",
                    item_index=item_index,
                )
            )
    content: dict[str, Any] = {
        "query": args.query,
        "mode_used": response.mode_used.value,
        "passages": passages,
        "matched_papers": response.total,
        "matched_passages": available,
    }
    if limit_omitted:
        content["more_matches"] = limit_omitted
        content["limit_hint"] = (
            f"{limit_omitted} further matching passages exist; raise `limit` (up to "
            f"{SEARCH_MAX_HITS}) or narrow the query"
        )
    if size_omitted:
        content["passages_omitted"] = size_omitted
        content["hint"] = (
            f"{size_omitted} further matching passages were omitted to fit the result size; "
            "narrow the query or read the paper directly"
        )
    if degraded or response.degraded:
        content["degraded"] = degraded or response.degraded
    scope_desc = f"@{paper.citation_key or paper.id}" if paper is not None else "the library"
    return ToolResult(
        content=content,
        evidence=evidence,
        summary=f"searched {scope_desc} for '{args.query[:60]}' ({len(passages)} passages)",
    )


async def _get_paper(ctx: ToolContext, args: GetPaperArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        authors = await authors_by_paper(session, [paper.id])
        content: dict[str, Any] = {
            "paper": {
                "id": str(paper.id),
                "citation_key": paper.citation_key,
                "title": paper.title,
                "authors": [a.name for a in authors.get(paper.id, [])[:20]],
                "authors_omitted": max(0, len(authors.get(paper.id, [])) - 20),
                "year": paper.year,
                "venue": paper.venue,
                "doi": paper.doi,
                "arxiv_id": paper.arxiv_id,
                "pmid": paper.pmid,
                "pmcid": paper.pmcid,
                "abstract": paper.abstract,
                "in_library": paper.in_library,
                "status": paper.status.value,
                "pdf_status": paper.pdf_status.value,
            }
        }
        if paper.in_library:
            classification = await analysis.classification_out(session, paper.id)
            if classification is not None:
                content["type"] = {
                    "key": classification.primary.key,
                    "name": classification.primary.name,
                    "secondary": [{"key": s.key, "name": s.name} for s in classification.secondary],
                    "confidence": classification.confidence,
                    "source": classification.source.value,
                }
            summary = await analysis.summary_out(session, paper.id)
            if summary is not None:
                content["tldr"] = summary.tldr
                content["summary"] = {f.key: f.value for f in summary.fields}
                content["contributions"] = summary.contributions
            labels = await label_service.paper_labels_out(session, paper.id)
            content["labels"] = [label.name for label in labels]
            counts = await paper_reference_counts(session, paper.id)
            citing_rows = (
                await session.execute(
                    select(Citation.citing_id)
                    .join(Paper, Paper.id == Citation.citing_id)
                    .where(Citation.cited_id == paper.id, Paper.in_library.is_(True))
                )
            ).all()
            content["counts"] = {
                "references": counts.total,
                "references_linked": counts.linked,
                "references_in_library": counts.in_library,
                "references_unresolved": counts.unresolved,
                "cited_by_library_papers": len(citing_rows),
            }
        key = paper.citation_key or str(paper.id)
        return ToolResult(
            content=content,
            evidence=[paper_evidence(paper)],
            summary=f"paper record of @{key}",
        )


async def _get_outline(ctx: ToolContext, args: GetOutlineArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        if not paper.in_library:
            return not_in_library(paper)
        rows = (
            (
                await session.execute(
                    select(PaperSection)
                    .where(PaperSection.paper_id == paper.id)
                    .order_by(PaperSection.ordinal, PaperSection.id)
                )
            )
            .scalars()
            .all()
        )
        sections = [
            {
                "ordinal": row.ordinal,
                "number": row.number,
                "heading": row.heading,
                "kind": row.kind.value,
                "page_from": row.page_from,
                "page_to": row.page_to,
            }
            for row in rows
        ]
        evidence = [
            Evidence(
                paper_id=paper.id,
                citation_key=paper.citation_key,
                page_from=row.page_from,
                page_to=row.page_to,
                section=row.heading or row.number,
                kind="outline",
                item_index=index,
            )
            for index, row in enumerate(rows)
        ]
        key = paper.citation_key or str(paper.id)
        content: dict[str, Any] = {"paper": paper_ref_out(paper), "sections": sections}
        used = 0
        kept = 0
        for section in sections:
            size = len(json.dumps(section, ensure_ascii=False))
            if kept and used + size > _PAGE_CHAR_BUDGET:
                break
            used += size
            kept += 1
        if kept < len(sections):
            content["sections"] = sections[:kept]
            content["sections_omitted"] = len(sections) - kept
            content["hint"] = (
                f"{len(sections) - kept} further sections were omitted to fit the result "
                "size; use read_paper on the section you need"
            )
            evidence = evidence[:kept]
        return ToolResult(
            content=content,
            evidence=evidence,
            summary=f"outline of @{key} ({kept} of {len(sections)} sections)",
        )


def _parse_pages(pages: str) -> tuple[int, int] | None:
    """``"4"`` or ``"4-6"`` -> ``(from, to)``, 1-based inclusive, else ``None``."""
    match = _PAGES_RE.match(pages)
    if match is None:
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) is not None else start
    if start < 1 or end < start:
        return None
    return start, end


def _match_section(sections: Sequence[PaperSection], wanted: str) -> PaperSection | None:
    """Match a section argument: the exact number first, then the heading
    (case-insensitive), then the 0-based ordinal."""
    for row in sections:
        if row.number is not None and row.number == wanted:
            return row
    lowered = wanted.lower()
    for row in sections:
        if row.heading is not None and row.heading.strip().lower() == lowered:
            return row
    if wanted.isdigit():
        ordinal = int(wanted)
        for row in sections:
            if row.ordinal == ordinal:
                return row
    return None


async def _read_paper(ctx: ToolContext, args: ReadPaperArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        if not paper.in_library:
            return not_in_library(paper)
        if args.section is not None and args.pages is not None:
            return error_result(
                "invalid_arguments",
                "pass either section or pages, not both",
                "Call read_paper again with only one of them.",
                "invalid arguments",
            )
        sections = (
            (
                await session.execute(
                    select(PaperSection)
                    .where(PaperSection.paper_id == paper.id)
                    .order_by(PaperSection.ordinal, PaperSection.id)
                )
            )
            .scalars()
            .all()
        )
        chunks = (
            (
                await session.execute(
                    select(Chunk)
                    .where(Chunk.paper_id == paper.id)
                    .order_by(Chunk.ordinal, Chunk.id)
                )
            )
            .scalars()
            .all()
        )
        if not sections and not chunks:
            return error_result(
                "not_parsed",
                f"@{paper.citation_key or paper.id} has no parsed full text yet",
                "Use get_paper for its metadata and summary.",
                "not parsed",
            )
        section_out: dict[str, Any] | None = None
        blocks: list[tuple[str, int | None, int | None]] = []
        if args.section is not None:
            section = _match_section(sections, args.section.strip())
            if section is None:
                listing = ", ".join(
                    f"{s.number or s.ordinal} {s.heading or ''}".strip() for s in sections[:8]
                )
                return error_result(
                    "section_not_found",
                    f"no section {args.section!r} in @{paper.citation_key or paper.id}",
                    f"Available sections: {listing or 'none'}.",
                    f"unknown section {args.section!r}",
                )
            section_out = {
                "ordinal": section.ordinal,
                "number": section.number,
                "heading": section.heading,
                "page_from": section.page_from,
                "page_to": section.page_to,
            }
            blocks = [
                (c.text, c.page_from, c.page_to)
                for c in chunks
                if c.section_id == section.id and c.text
            ]
            if not blocks:
                blocks = [(section.text, section.page_from, section.page_to)]
        elif args.pages is not None:
            parsed = _parse_pages(args.pages)
            if parsed is None:
                return error_result(
                    "invalid_arguments",
                    f"cannot read pages {args.pages!r}",
                    'Use a page number or range like "4" or "4-6".',
                    "invalid pages",
                )
            start_page, end_page = parsed
            selected = [
                c
                for c in chunks
                if c.page_to is not None
                and c.page_from is not None
                and c.page_to >= start_page
                and c.page_from <= end_page
            ]
            if not selected:
                page_tos = [c.page_to for c in chunks if c.page_to is not None]
                section_tos = [s.page_to for s in sections if s.page_to is not None]
                max_page = max([*page_tos, *section_tos], default=0)
                return error_result(
                    "section_out_of_range",
                    f"pages {start_page}-{end_page} are outside @{paper.citation_key or paper.id}",
                    f"The paper has {max_page} pages; ask for a range within 1-{max_page}.",
                    "pages out of range",
                )
            blocks = [(c.text, c.page_from, c.page_to) for c in selected]
        else:
            blocks = [(c.text, c.page_from, c.page_to) for c in chunks if c.text]
            if not blocks:
                blocks = [(s.text, s.page_from, s.page_to) for s in sections if s.text]
        # Assemble the text as blocks, remembering each block's character span so the
        # evidence pages come from the blocks the returned slice actually covers — never from
        # the requested bounds.
        full_text = "\n\n".join(block[0] for block in blocks)
        spans: list[tuple[int, int, int | None, int | None]] = []
        position = 0
        for text, page_from, page_to in blocks:
            spans.append((position, position + len(text), page_from, page_to))
            position += len(text) + 2
        start = args.cursor or 0
        if start > len(full_text):
            return error_result(
                "invalid_arguments",
                f"cursor {start} is past the end of the text ({len(full_text)} characters)",
                "Omit cursor to read from the start.",
                "cursor out of range",
            )
        end = min(len(full_text), start + READ_SLICE_MAX_CHARS)
        slice_text = full_text[start:end]
        next_cursor = end if end < len(full_text) else None
        covered = [span for span in spans if span[0] < end and span[1] > start]
        page_froms = [span[2] for span in covered if span[2] is not None]
        page_tos = [span[3] for span in covered if span[3] is not None]
        content: dict[str, Any] = {
            "paper": paper_ref_out(paper),
            "section": section_out,
            "pages": {
                "from": min(page_froms) if page_froms else None,
                "to": max(page_tos) if page_tos else None,
            },
            "text": slice_text,
            "total_chars": len(full_text),
            "next_cursor": next_cursor,
        }
        key = paper.citation_key or str(paper.id)
        label = f"@{key}"
        if args.section is not None:
            label += f" section {args.section}"
        elif args.pages is not None:
            label += f" pp. {args.pages}"
        return ToolResult(
            content=content,
            evidence=[
                Evidence(
                    paper_id=paper.id,
                    citation_key=paper.citation_key,
                    page_from=content["pages"]["from"],
                    page_to=content["pages"]["to"],
                    section=section_out["heading"] if section_out else None,
                    kind="passage",
                )
            ],
            summary=f"read {label}",
        )


def _context_sentences(row: Citation) -> list[dict[str, Any]]:
    """The edge's in-text citation contexts as ``[{sentence, page}]``, capped."""
    raw = row.contexts
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("sentence"), str):
            out.append({"sentence": item["sentence"], "page": item.get("page")})
        if len(out) >= _MAX_SENTENCES_PER_EDGE:
            break
    return out


async def _edge_out(
    session: AsyncSession, row: Citation, citing: Paper, cited: Paper | None
) -> dict[str, Any]:
    types, _human_override, _llm = (await analysis.edge_classifications(session, [row.id])).get(
        row.id, ([], False, [])
    )
    item: dict[str, Any] = {
        "types": [t.key for t in types],
        "sentences": _context_sentences(row),
    }
    if cited is not None:
        item["cited"] = paper_ref_out(cited)
        item["raw"] = None
    else:
        item["cited"] = None
        fields = parse_raw_reference(row.raw_reference) if row.raw_reference else None
        item["raw"] = {
            "reference": row.raw_reference,
            "title": row.raw_title
            or (fields.title if fields else None)
            or display_title(row, None),
            "authors": row.raw_authors
            or (display_authors(fields.authors) if fields and fields.authors else None),
            "year": row.raw_year or (fields.year if fields else None),
            "venue": row.raw_venue or (fields.venue if fields else None),
            "url": row.raw_url,
        }
    return item


def _effective_type_predicate(type_key: str) -> Any:
    """An edge matches ``type_key`` through its **effective** types: a ``human`` classification
    row wins over the ``llm`` rows entirely (the same rule as the search ``cites`` filter)."""
    human_exists = (
        select(1)
        .select_from(CitationClassification)
        .where(
            CitationClassification.citation_id == Citation.id,
            CitationClassification.source == ClassificationSource.HUMAN,
        )
        .exists()
    )
    return (
        select(1)
        .select_from(CitationClassification)
        .join(CitationType, CitationType.id == CitationClassification.citation_type_id)
        .where(
            CitationClassification.citation_id == Citation.id,
            CitationType.key == type_key,
            or_(
                CitationClassification.source == ClassificationSource.HUMAN,
                ~human_exists,
            ),
        )
        .exists()
    )


async def _get_references(ctx: ToolContext, args: GetReferencesArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        stmt = select(Citation).where(Citation.citing_id == paper.id)
        if args.type is not None:
            stmt = stmt.where(_effective_type_predicate(args.type))
        offset = args.cursor or 0
        stmt = (
            stmt.order_by(Citation.created_at.asc(), Citation.id.asc())
            .offset(offset)
            .limit(_EDGES_PAGE)
        )
        rows = (await session.execute(stmt)).scalars().all()
        cited_ids = [row.cited_id for row in rows if row.cited_id is not None]
        cited_by_id: dict[UUID, Paper] = {}
        if cited_ids:
            cited_papers = (
                (await session.execute(select(Paper).where(Paper.id.in_(cited_ids))))
                .scalars()
                .all()
            )
            cited_by_id = {p.id: p for p in cited_papers}
        items: list[dict[str, Any]] = []
        evidence: list[Evidence] = []
        used = 0
        for row in rows:
            item = await _edge_out(
                session, row, paper, cited_by_id.get(row.cited_id) if row.cited_id else None
            )
            item_size = len(json.dumps(item, ensure_ascii=False, default=str))
            if items and used + item_size > _PAGE_CHAR_BUDGET:
                break
            used += item_size
            items.append(item)
            item_index = len(items) - 1
            cited = cited_by_id.get(row.cited_id) if row.cited_id else None
            if cited is not None:
                evidence.append(paper_evidence(cited, item_index=item_index))
            for sentence in item["sentences"]:
                page_no = sentence["page"]
                if isinstance(page_no, int):
                    evidence.append(
                        Evidence(
                            paper_id=paper.id,
                            citation_key=paper.citation_key,
                            page_from=page_no,
                            page_to=page_no,
                            kind="references",
                            item_index=item_index,
                        )
                    )
        has_more = len(rows) > len(items)
        key = paper.citation_key or str(paper.id)
        return ToolResult(
            content={
                "paper": paper_ref_out(paper),
                "references": items,
                "next_cursor": str(offset + len(items)) if has_more else None,
            },
            evidence=evidence,
            summary=f"references of @{key} ({len(items)} edges)",
        )


async def _get_citing(ctx: ToolContext, args: GetCitingArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        predicate = await library_predicate(session)
        offset = args.cursor or 0
        stmt = (
            select(Citation)
            .where(
                Citation.cited_id == paper.id,
                Citation.citing_id.in_(select(Paper.id).where(predicate)),
            )
            .order_by(Citation.created_at.asc(), Citation.id.asc())
            .offset(offset)
            .limit(_EDGES_PAGE)
        )
        rows = (await session.execute(stmt)).scalars().all()
        citing_by_id: dict[UUID, Paper] = {}
        if rows:
            citing_papers = (
                (
                    await session.execute(
                        select(Paper).where(Paper.id.in_([row.citing_id for row in rows]))
                    )
                )
                .scalars()
                .all()
            )
            citing_by_id = {p.id: p for p in citing_papers}
        items: list[dict[str, Any]] = []
        evidence: list[Evidence] = []
        used = 0
        for row in rows:
            item = await _edge_out(session, row, citing_by_id[row.citing_id], paper)
            item["citing"] = paper_ref_out(citing_by_id[row.citing_id])
            item_size = len(json.dumps(item, ensure_ascii=False, default=str))
            if items and used + item_size > _PAGE_CHAR_BUDGET:
                break
            used += item_size
            items.append(item)
            item_index = len(items) - 1
            evidence.append(paper_evidence(citing_by_id[row.citing_id], item_index=item_index))
            for sentence in item["sentences"]:
                page_no = sentence["page"]
                if isinstance(page_no, int):
                    evidence.append(
                        Evidence(
                            paper_id=row.citing_id,
                            citation_key=citing_by_id[row.citing_id].citation_key,
                            page_from=page_no,
                            page_to=page_no,
                            kind="citing",
                            item_index=item_index,
                        )
                    )
        has_more = len(rows) > len(items)
        key = paper.citation_key or str(paper.id)
        return ToolResult(
            content={
                "paper": paper_ref_out(paper),
                "citing": items,
                "next_cursor": str(offset + len(items)) if has_more else None,
            },
            evidence=evidence,
            summary=f"papers citing @{key} ({len(items)} edges)",
        )


async def _get_my_notes(ctx: ToolContext, args: GetMyNotesArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        row = await session.get(UserPaperState, (ctx.user_id, paper.id))
        note_md = row.note_md if row is not None else None
        start = args.cursor or 0
        total = len(note_md) if note_md is not None else 0
        next_cursor: str | None = None
        slice_md: str | None = None
        if note_md is not None:
            if start > total:
                return error_result(
                    "invalid_arguments",
                    f"cursor {start} is past the end of the note ({total} characters)",
                    "Omit cursor to read from the start.",
                    "cursor out of range",
                )
            end = min(total, start + READ_SLICE_MAX_CHARS)
            slice_md = note_md[start:end]
            if end < total:
                next_cursor = str(end)
        key = paper.citation_key or str(paper.id)
        return ToolResult(
            content={
                "paper": paper_ref_out(paper),
                "note_md": slice_md,
                "total_chars": total,
                "next_cursor": next_cursor,
                "updated_at": row.updated_at.isoformat()
                if row is not None and row.updated_at
                else None,
            },
            evidence=[Evidence(paper_id=paper.id, citation_key=paper.citation_key, kind="notes")],
            summary=f"your note on @{key}",
        )


async def _get_my_annotations(ctx: ToolContext, args: GetMyAnnotationsArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        offset = args.cursor or 0
        rows = (
            (
                await session.execute(
                    select(Annotation)
                    .where(Annotation.paper_id == paper.id, Annotation.user_id == ctx.user_id)
                    .order_by(Annotation.page.asc(), Annotation.id.asc())
                    .offset(offset)
                    .limit(_ANNOTATIONS_PAGE)
                )
            )
            .scalars()
            .all()
        )
        items: list[dict[str, Any]] = []
        evidence: list[Evidence] = []
        used = 0
        for row in rows:
            item = {
                "page": row.page,
                "quote": row.quote,
                "note_md": row.note_md,
                "color": row.color.value,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            item_size = len(json.dumps(item, ensure_ascii=False, default=str))
            if items and used + item_size > _PAGE_CHAR_BUDGET:
                break
            used += item_size
            items.append(item)
            evidence.append(
                Evidence(
                    paper_id=paper.id,
                    citation_key=paper.citation_key,
                    page_from=row.page,
                    page_to=row.page,
                    kind="annotations",
                    item_index=len(items) - 1,
                )
            )
        has_more = len(rows) > len(items)
        key = paper.citation_key or str(paper.id)
        return ToolResult(
            content={
                "paper": paper_ref_out(paper),
                "annotations": items,
                "next_cursor": str(offset + len(items)) if has_more else None,
            },
            evidence=evidence,
            summary=f"your annotations on @{key} ({len(items)})",
        )


async def _propose_note(ctx: ToolContext, args: ProposeNoteArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await _resolve(ctx, session, args.paper)
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
    if not paper.in_library:
        return not_in_library(paper)
    if ctx.propose is None:
        return error_result(
            "not_available",
            "note proposals are not available on this surface",
            "propose_note is only offered in the chat; the MCP tools are read-only.",
            "proposal unavailable",
        )
    proposal_id = await ctx.propose(paper.id, args.mode, args.text)
    key = paper.citation_key or str(paper.id)
    return ToolResult(
        content={
            "status": "awaiting_user_confirmation",
            "proposal_id": str(proposal_id),
            "paper": paper_ref_out(paper),
            "mode": args.mode.value,
        },
        proposal_id=proposal_id,
        evidence=[paper_evidence(paper)],
        summary=f"proposed a note on @{key}",
    )


# --- the tool specs -------------------------------------------------------------------------------

_BOTH_SURFACES = frozenset({ToolSurface.CHAT, ToolSurface.MCP})
_CHAT_ONLY = frozenset({ToolSurface.CHAT})

TOOLS: list[ToolSpec[Any]] = [
    ToolSpec(
        name="search_library",
        description=(
            "Search the user's library (hybrid: full text + semantic) and return the matching "
            "passages with their paper, citation key, section, page range and text (each at "
            "most 700 characters, cut around the match). Annotation hits are part of the team's "
            "shared view, reported only as `by_you` (never another user's name). Use it to find "
            'where something is written before answering. `scope="paper"` (the default in a '
            'paper conversation) searches only that paper; `scope="library"` searches the '
            "whole library; an explicit `paper` argument always wins."
        ),
        args_model=SearchLibraryArgs,
        handler=_search_library,
        describe=lambda args: (
            f"Searched your library for '{args.query[:60]}'"
            + (f" in {args.paper}" if args.paper else "")
        ),
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="get_paper",
        description=(
            "One paper's record: metadata (title, authors, year, venue, identifiers, abstract), "
            "whether it is in the library, and for library papers its type, TL;DR, summary "
            "fields, labels and counts. References (not in the library) give metadata and "
            "abstract only."
        ),
        args_model=GetPaperArgs,
        handler=_get_paper,
        describe=lambda args: f"Read the paper record of {args.paper or 'the scope paper'}",
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="get_outline",
        description=(
            "The section outline of a library paper: ordinal, number, heading, kind and page "
            "range of every section, in document order. Use it to pick a section for "
            "read_paper."
        ),
        args_model=GetOutlineArgs,
        handler=_get_outline,
        describe=lambda args: f"Read the outline of {args.paper or 'the scope paper'}",
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="read_paper",
        description=(
            "Read a library paper's full text: one section (`section`: its number, heading or "
            '0-based ordinal), a page range (`pages`: "4" or "4-6"), or the whole paper. The '
            "text is capped at 8000 characters per call; follow `next_cursor` for the rest."
        ),
        args_model=ReadPaperArgs,
        handler=_read_paper,
        describe=lambda args: (
            f"Read {args.paper or 'the scope paper'}"
            + (f" section {args.section}" if args.section else "")
            + (f" pp. {args.pages}" if args.pages else "")
        ),
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="get_references",
        description=(
            "The references of a paper: each cited paper (citation key, title, in_library) or "
            "the reference as written, the edge's effective citation types, and the in-text "
            "sentences that cite it with their pages. `type` filters by the effective "
            "citation-type key; `cursor` pages through the list."
        ),
        args_model=GetReferencesArgs,
        handler=_get_references,
        describe=lambda args: (
            f"Listed the references of {args.paper or 'the scope paper'}"
            + (f" (type {args.type})" if args.type else "")
        ),
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="get_citing",
        description=(
            "The library papers that cite this paper, with the edge's citation types and the "
            "in-text sentences (with pages). `cursor` pages through the list."
        ),
        args_model=GetCitingArgs,
        handler=_get_citing,
        describe=lambda args: f"Listed the papers citing {args.paper or 'the scope paper'}",
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="get_my_notes",
        description=(
            'Your own note on a paper (the "Human notes" of its paper page), paginated by '
            "`cursor` when longer than one slice."
        ),
        args_model=GetMyNotesArgs,
        handler=_get_my_notes,
        describe=lambda args: f"Read your note on {args.paper or 'the scope paper'}",
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="get_my_annotations",
        description=(
            "Your highlights and comments on a paper's PDF: quote, page, note and color, "
            "paginated by `cursor`."
        ),
        args_model=GetMyAnnotationsArgs,
        handler=_get_my_annotations,
        describe=lambda args: f"Read your annotations on {args.paper or 'the scope paper'}",
        surfaces=_BOTH_SURFACES,
    ),
    ToolSpec(
        name="propose_note",
        description=(
            "Propose text for the user's note on a library paper (Markdown). Nothing is saved "
            "yet: the proposal is returned as awaiting_user_confirmation and the user confirms "
            "or dismisses it. Use it only when the user asks to save, note or write something "
            "down. Chat only — not offered over MCP."
        ),
        args_model=ProposeNoteArgs,
        handler=_propose_note,
        describe=lambda args: (
            f"Proposed a note on {args.paper or 'the scope paper'} ({args.mode.value})"
        ),
        read_only=False,
        surfaces=_CHAT_ONLY,
    ),
]
