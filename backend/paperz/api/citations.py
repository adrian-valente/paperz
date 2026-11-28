"""Citations of a paper with their types and contexts; human citation-type overrides (design §11).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.

T19 stub style (as in T8a): the handler returns a fixed, schema-valid example and never touches
the database, so the frontend (T23) can be built against the contract now. T22 replaces the
body — writes a ``citation_classifications`` row with ``source = human`` (never overwritten by
reprocessing; the LLM rows stay visible as ``llm_suggestion``) and returns the updated edge —
and returns 404 for an unknown citation id. Paths, models and status codes are the contract.
"""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import CurrentUser
from paperz.contracts.domain import (
    ClassificationSource,
    PaperStatus,
    PdfStatus,
    SectionKind,
    SourceName,
)
from paperz.core.db import get_session
from paperz.schemas.analysis import TypeRef
from paperz.schemas.citations import CitationContext, CitationPatchRequest, CitationTypeAssignment
from paperz.schemas.papers import (
    CitationEdge,
    CitationTargetKind,
    PaperListItem,
)

router = APIRouter(tags=["citations"])

_STUB_CITING_ID = UUID("11111111-2222-4222-8222-222222222222")
_STUB_CITED_ID = UUID("33333333-4444-4444-8444-444444444444")
_STUB_T0 = datetime(2026, 11, 28, 16, 45, 0, tzinfo=UTC)


def _example_edge(citation_id: UUID) -> CitationEdge:
    """The example edge the T19 stub returns: a resolved library target with a human
    ``uses_method`` override, the LLM's ``builds_on`` suggestion, and two GROBID contexts."""
    citing = PaperListItem(
        id=_STUB_CITING_ID,
        title="Attention Is All You Need",
        authors=[],
        year=2017,
        venue="NeurIPS",
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        is_seed=True,
        min_depth=0,
        citation_key="vaswani2017attention",
        citing_count=3,
        primary_type=TypeRef(key="method", name="Method / tool / algorithm"),
        created_at=_STUB_T0,
    )
    cited = PaperListItem(
        id=_STUB_CITED_ID,
        title="Deep Residual Learning for Image Recognition",
        authors=[],
        year=2016,
        venue="CVPR",
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        is_seed=False,
        min_depth=1,
        citation_key="he2016deep",
        citing_count=12,
        primary_type=TypeRef(key="method", name="Method / tool / algorithm"),
        created_at=_STUB_T0,
    )
    contexts = [
        CitationContext(
            sentence="Following He et al. (2016), we use residual connections around each "
            "sub-layer.",
            section_kind=SectionKind.METHODS,
            page=4,
        ),
        CitationContext(
            sentence="Our best models use the same residual setup as ResNet.",
            section_kind=SectionKind.RESULTS,
            page=8,
        ),
    ]
    return CitationEdge(
        id=citation_id,
        citing=citing,
        cited=cited,
        kind=CitationTargetKind.LIBRARY,
        raw_reference=None,
        sources=[SourceName.S2],
        contexts=[c.sentence for c in contexts],
        context_details=contexts,
        types=[
            CitationTypeAssignment(
                key="uses_method",
                confidence=1.0,
                rationale="Set by a human: the Transformer adopts ResNet's residual blocks.",
                source=ClassificationSource.HUMAN,
            )
        ],
        human_override=True,
        llm_suggestion=[
            CitationTypeAssignment(
                key="builds_on",
                confidence=0.7,
                rationale="The paper extends residual learning to attention-based models.",
                source=ClassificationSource.LLM,
            )
        ],
    )


@router.patch("/citations/{citation_id}", response_model=CitationEdge)
async def patch_citation(
    citation_id: UUID,
    body: CitationPatchRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CitationEdge:
    """Human citation-type override (design §11, §6.5(d)). T22 writes ``citation_classifications``
    rows with ``source = human`` for ``body.types`` (reprocessing never overwrites them; the LLM
    rows stay visible as ``llm_suggestion``) and returns the updated edge; 404 for an unknown
    citation id.

    T19 stub: returns the example edge with the override applied.
    """
    return _example_edge(citation_id)
