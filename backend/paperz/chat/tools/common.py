"""Shared helpers of the chat tools (sprint 7, lane C1): paper resolution by citation key or
UUID, the domain errors as tool results, and the evidence builders.

Every tool that takes a ``paper`` argument accepts either the paper's citation key
(``devlin2019bert`` or ``@devlin2019bert``) or its UUID; both resolve to the same row
(``papers.citation_key`` is unique where set).
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.chat import ChatScope, Evidence, ToolError, ToolResult
from paperz.models.papers import Paper

__all__ = [
    "error_result",
    "not_in_library",
    "paper_evidence",
    "paper_not_found",
    "paper_ref_out",
    "resolve_paper",
    "resolve_tool_paper",
]


async def resolve_paper(session: AsyncSession, ref: str) -> Paper | None:
    """Resolve a ``paper`` tool argument — a citation key (with or without the leading ``@``)
    or a UUID — to its paper row, or ``None`` when no paper matches exactly."""
    value = ref.strip().lstrip("@").strip()
    if not value:
        return None
    try:
        paper_id = UUID(value)
    except ValueError:
        paper_id = None
    if paper_id is not None:
        return await session.get(Paper, paper_id)
    return (
        await session.execute(select(Paper).where(Paper.citation_key == value))
    ).scalar_one_or_none()


async def resolve_tool_paper(
    session: AsyncSession,
    ref: str | None,
    *,
    scope: ChatScope,
    scope_paper_id: UUID | None,
) -> Paper | ToolResult:
    """Resolve a tool's ``paper`` argument for a handler: ``None`` (omitted) defaults to the
    conversation's paper in the paper scope and is an ``invalid_arguments`` error in the library
    scope. A citation key matches exactly first, then case-insensitively — several
    case-insensitive matches are an ``ambiguous_paper`` error listing the candidates (never a
    random pick)."""
    if ref is not None and not ref.strip():
        return paper_not_found(ref)
    if ref is None:
        if scope is ChatScope.PAPER and scope_paper_id is not None:
            paper = await session.get(Paper, scope_paper_id)
            if paper is not None:
                return paper
            return paper_not_found(str(scope_paper_id))
        return error_result(
            "invalid_arguments",
            "no paper given and this conversation covers the whole library",
            'Pass `paper`: the citation key (e.g. "devlin2019bert") or the UUID of a paper a '
            "tool returned.",
            "no paper",
        )
    value = ref.strip().lstrip("@").strip()
    try:
        paper_id = UUID(value)
    except ValueError:
        paper_id = None
    if paper_id is not None:
        paper = await session.get(Paper, paper_id)
        return paper if paper is not None else paper_not_found(ref)
    paper = await resolve_paper(session, value)
    if paper is not None:
        return paper
    rows = (
        (
            await session.execute(
                select(Paper).where(func.lower(Paper.citation_key) == value.lower())
            )
        )
        .scalars()
        .all()
    )
    if len(rows) == 1:
        return rows[0]
    if len(rows) > 1:
        candidates = ", ".join(sorted(r.citation_key or str(r.id) for r in rows))
        return error_result(
            "ambiguous_paper",
            f"{ref!r} matches several papers: {candidates}",
            "Use the exact citation key or the paper's UUID.",
            "ambiguous paper",
        )
    return paper_not_found(ref)


def paper_ref_out(paper: Paper) -> dict[str, object]:
    """The compact paper reference used inside tool results."""
    return {
        "id": str(paper.id),
        "citation_key": paper.citation_key,
        "title": paper.title,
        "in_library": paper.in_library,
    }


def paper_evidence(paper: Paper, kind: str = "paper", *, item_index: int | None = None) -> Evidence:
    """The ``kind="paper"`` evidence of a paper record (no pages), optionally attached to the
    content item at ``item_index``."""
    return Evidence(
        paper_id=paper.id, citation_key=paper.citation_key, kind=kind, item_index=item_index
    )


def error_result(code: str, message: str, hint: str | None, summary: str) -> ToolResult:
    """A domain error as data (harness rule 3)."""
    return ToolResult(
        error=ToolError(code=code, message=message, hint=hint),
        summary=summary,
    )


def paper_not_found(ref: str) -> ToolResult:
    return error_result(
        "paper_not_found",
        f"no paper matches {ref!r}",
        'Use a citation key (e.g. "devlin2019bert") or the UUID of a paper a tool returned.',
        f"unknown paper {ref!r}",
    )


def not_in_library(paper: Paper) -> ToolResult:
    key = paper.citation_key or str(paper.id)
    return error_result(
        "not_in_library",
        f"@{key} is a reference, not a paper of your library",
        "References give metadata and abstract only; full text, outline and figures need a "
        "library paper. Add it to your library first.",
        f"@{key} not in library",
    )
