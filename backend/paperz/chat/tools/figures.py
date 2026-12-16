"""The ``get_figures`` tool: figure and table captions of a paper (sprint 7, lane F1).

Reads the paper's ``paper_figures`` rows (written by the parse step, backfilled from the
stored TEI by ``paperz.devtools.backfill_figures``) and returns them in document order: kind
(``figure``/``table``), label (the number as written, e.g. ``"3"`` or ``"S1"``), caption (capped,
with ``truncated`` marked), page, and ``ordinal`` (its position in the whole list). ``offset``
pages through a long list. Like C1's ``search_library`` and ``get_outline``, the tool fits its
own character budget — whole items only, a ``figures_omitted`` count and a hint — so the
registry's shrinker never has to cut the list; every evidence entry carries its item's
``item_index`` (0-based within the returned page; each item also carries its absolute
``ordinal``), ``kind="figures"`` with the item's page, so the registry drops exactly the evidence
of an item it drops.

The ``paper`` argument is a citation key or UUID and defaults to the scope paper in a paper
chat (see :func:`paperz.chat.tools.common.resolve_tool_paper`); a reference (not in the
library) answers ``not_in_library``, a library paper without figures an empty list with a hint.
Both surfaces (chat and MCP).
"""

import json
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from paperz.chat.tools.common import (
    error_result,
    not_in_library,
    paper_ref_out,
    resolve_tool_paper,
)
from paperz.contracts.chat import (
    TOOL_RESULT_MAX_CHARS,
    Evidence,
    ToolContext,
    ToolResult,
    ToolSpec,
    ToolSurface,
)
from paperz.models.figures import PaperFigure

__all__ = ["TOOLS"]

#: A caption is cut at this many characters (on a word boundary, with an ellipsis); the item
#: is marked ``truncated``.
FIGURE_CAPTION_MAX_CHARS = 600

#: Character budget of one returned page, well under ``TOOL_RESULT_MAX_CHARS`` so the registry's
#: cap never has to shrink it (which would drop items) — the same margin C1's tools use.
_FIGURES_CHAR_BUDGET = TOOL_RESULT_MAX_CHARS - 2000

_BOTH_SURFACES = frozenset({ToolSurface.CHAT, ToolSurface.MCP})


class GetFiguresArgs(BaseModel):
    paper: str | None = Field(
        default=None,
        description=(
            'The paper: its citation key (e.g. "devlin2019bert") or its UUID. In a paper '
            "conversation it defaults to that paper; in a library conversation it is required."
        ),
    )
    offset: int = Field(
        default=0,
        ge=0,
        description=(
            "Skip this many figures/tables (the list is in document order); use the "
            "`next_offset` of a previous call to page through a long list."
        ),
    )


def _cap_caption(caption: str | None) -> tuple[str | None, bool]:
    """Cut ``caption`` at :data:`FIGURE_CAPTION_MAX_CHARS` on a word boundary; returns the text
    and whether it was truncated."""
    if caption is None or len(caption) <= FIGURE_CAPTION_MAX_CHARS:
        return caption, False
    cut = caption[:FIGURE_CAPTION_MAX_CHARS]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return cut.rstrip() + " …", True


async def _get_figures(ctx: ToolContext, args: GetFiguresArgs) -> ToolResult:
    async with ctx.sessionmaker() as session:
        resolved = await resolve_tool_paper(
            session, args.paper, scope=ctx.scope, scope_paper_id=ctx.scope_paper_id
        )
        if isinstance(resolved, ToolResult):
            return resolved
        paper = resolved
        if not paper.in_library:
            return not_in_library(paper)
        rows = (
            (
                await session.execute(
                    select(PaperFigure)
                    .where(PaperFigure.paper_id == paper.id)
                    .order_by(PaperFigure.ordinal, PaperFigure.id)
                )
            )
            .scalars()
            .all()
        )
        key = paper.citation_key or str(paper.id)
        if not rows:
            return ToolResult(
                content={
                    "paper": paper_ref_out(paper),
                    "figures": [],
                    "total": 0,
                    "offset": 0,
                    "hint": (
                        f"@{key} has no figures or tables extracted; the paper may not be "
                        "parsed yet — use get_outline or read_paper for its text"
                    ),
                },
                summary=f"no figures of @{key}",
            )
        if args.offset >= len(rows):
            return error_result(
                "invalid_arguments",
                f"offset {args.offset} is past the end of @{key}'s figure list ({len(rows)} items)",
                "Omit offset (or use a smaller one) to read from the start.",
                "offset out of range",
            )
        page_rows = rows[args.offset :]
        items: list[dict[str, Any]] = []
        evidence: list[Evidence] = []
        used = 0
        for row in page_rows:
            caption, truncated = _cap_caption(row.caption)
            item: dict[str, Any] = {
                "ordinal": row.ordinal,
                "kind": row.kind,
                "label": row.label,
                "caption": caption,
                "page": row.page,
            }
            if truncated:
                item["truncated"] = True
            item_size = len(json.dumps(item, ensure_ascii=False, default=str))
            if items and used + item_size > _FIGURES_CHAR_BUDGET:
                break  # whole items only: the rest are counted below, never cut mid-item
            used += item_size
            item_index = len(items)  # 0-based within the returned page
            items.append(item)
            evidence.append(
                Evidence(
                    paper_id=paper.id,
                    citation_key=paper.citation_key,
                    page_from=row.page,
                    page_to=row.page,
                    kind="figures",
                    item_index=item_index,
                )
            )
        next_offset = args.offset + len(items)
        has_more = next_offset < len(rows)
        content: dict[str, Any] = {
            "paper": paper_ref_out(paper),
            "figures": items,
            "total": len(rows),
            "offset": args.offset,
            "next_offset": next_offset if has_more else None,
        }
        omitted = len(page_rows) - len(items)
        if omitted:
            content["figures_omitted"] = omitted
        if has_more:
            hint = f"call get_figures with offset={next_offset} for the rest"
            if omitted:
                hint = (
                    f"{omitted} further figures/tables were omitted to fit the result size; " + hint
                )
            content["hint"] = hint
        return ToolResult(
            content=content,
            evidence=evidence,
            summary=(
                f"figures and tables of @{key} ({len(items)} of {len(rows)}, offset {args.offset})"
            ),
        )


TOOLS: list[ToolSpec[Any]] = [
    ToolSpec(
        name="get_figures",
        description=(
            "The figures and tables of a library paper, in document order. Each item has: "
            '`kind` ("figure" or "table"), `label` (the number or suffix as written, e.g. "3" '
            'or "S1" — "Figure 3" is kind "figure" with label "3"), `caption` (capped at 600 '
            "characters, marked `truncated` when cut), `page`, and `ordinal` (its position in "
            "the whole list). `offset` pages through long lists (`next_offset` in the result "
            "points at the rest); evidence item indexes are 0-based within the returned page. "
            "Use it when the user asks about a figure or table — what it shows, which one "
            "illustrates something, what a table reports, or on which page it is. A paper "
            "without extracted figures answers with an empty list and a hint."
        ),
        args_model=GetFiguresArgs,
        handler=_get_figures,
        describe=lambda args: (
            f"Listed the figures and tables of {args.paper or 'the scope paper'}"
            + (f" (offset {args.offset})" if args.offset else "")
        ),
        surfaces=_BOTH_SURFACES,
    ),
]
