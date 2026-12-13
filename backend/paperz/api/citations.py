"""Citations of a paper with their types and contexts; human citation-type overrides (design §11).

``PATCH /citations/{id}`` replaces the ``citation_classifications`` rows with ``source = human``
for the edge (reprocessing never overwrites them; the LLM rows stay visible as
``llm_suggestion``) and returns the updated edge. 404 for an unknown citation id or an unknown
citation-type key; 409 ``not_in_library`` when the edge's citing paper is a reference (the
library model's write guard: only library citers get human citation-type overrides).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin import outputs as analysis
from paperz.auth.deps import CurrentUser
from paperz.contracts.domain import ClassificationSource
from paperz.core.db import get_session
from paperz.models.analysis import CitationClassification, CitationType
from paperz.models.papers import Citation, Paper
from paperz.references.display import display_title
from paperz.schemas.citations import CitationPatchRequest
from paperz.schemas.papers import CitationEdge

router = APIRouter(tags=["citations"])


@router.patch("/citations/{citation_id}", response_model=CitationEdge)
async def patch_citation(
    citation_id: UUID,
    body: CitationPatchRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CitationEdge:
    """Human citation-type override (design §11, §6.5(d)). Replaces the edge's
    ``citation_classifications`` rows with ``source = human`` for ``body.types`` (resolved
    against the active ``citation_types`` rows; 404 on an unknown key) and returns the updated
    edge. The ``llm`` rows are never touched, so they stay visible as ``llm_suggestion``.
    409 ``not_in_library`` when the edge's *citing* paper is a reference — citation-type
    overrides are a library-citer write."""
    row = await session.get(Citation, citation_id)
    if row is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="citation not found")
    citing = await session.get(Paper, row.citing_id)
    if citing is None or not citing.in_library:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT, detail="not_in_library"
        ) from None
    type_rows = (
        (
            await session.execute(
                select(CitationType).where(
                    CitationType.key.in_(body.types), CitationType.active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    known = {t.key: t for t in type_rows}
    unknown = [key for key in body.types if key not in known]
    if unknown:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"unknown citation type keys: {', '.join(sorted(unknown))}",
        )
    await session.execute(
        delete(CitationClassification).where(
            CitationClassification.citation_id == citation_id,
            CitationClassification.source == ClassificationSource.HUMAN,
        )
    )
    # A human override defaults to full confidence; human rows carry no model/prompt version
    # (they are not LLM outputs, so staleness never applies to them).
    confidence = body.confidence if body.confidence is not None else 1.0
    for key in body.types:
        session.add(
            CitationClassification(
                citation_id=citation_id,
                citation_type_id=known[key].id,
                confidence=confidence,
                rationale=body.rationale,
                source=ClassificationSource.HUMAN,
            )
        )
    await session.flush()
    await session.commit()
    edge = (await analysis.edges_out(session, [row]))[0]
    # The server-side display title (what the paper wrote) on the returned edge.
    edge.display_title = display_title(row, edge.cited.title if edge.cited is not None else None)
    return edge
