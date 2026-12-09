"""U2 API tests: the ``basis`` field on the paper detail's classification and the agreement
between the API's per-output staleness and the sub-steps' ``is_current`` for the two U2 cases.

``GET /api/v1/papers/{id}`` exposes ``classification.basis`` (``"abstract"`` when the type was
classified from the title + abstract of a paper without a PDF, ``"full_text"`` otherwise,
``null`` for human overrides). The per-output staleness entry of the type output agrees with the
``classify_type`` sub-step's ``is_current`` in both directions: an abstract-basis row is current
for a parked ``needs_pdf`` paper, and stale (reason "classified from abstract") for a paper with
parsed text — added here as new cases of the agreement test in ``test_paper_page_status.py``.

Same fixture pattern as ``test_paper_page_status.py``: the routes' session overridden to the ``db``
fixture (rolled back after each test); the taxonomy/prompt rows are the migration seeds.
"""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus, PdfStatus
from paperz.contracts.fakes import FakeLlmClient
from paperz.models.analysis import PaperClassification, PaperType
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.pipeline.steps.analyze.extract_artifacts import ExtractArtifactsSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep
from paperz.schemas.analysis import AnalysisOutputOut
from paperz.schemas.papers import PaperDetail
from tests.test_abstract_basis_support import (
    LONG_ABSTRACT,
    active_prompts,
    build_substep,
    classify_responder,
    make_analysis_ctx,
    make_llm,
    make_reader,
    seed_parsed,
)
from tests.test_api_analysis_support import make_classification, make_paper
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


async def _detail(client: httpx.AsyncClient, paper_id: UUID) -> PaperDetail:
    response = await client.get(f"/api/v1/papers/{paper_id}")
    assert response.status_code == 200
    return PaperDetail.model_validate(response.json())


def _by_name(detail: PaperDetail) -> dict[str, AnalysisOutputOut]:
    return {output.name.value: output for output in detail.analysis_outputs}


async def _assert_api_and_substeps_agree(
    client: httpx.AsyncClient, db: AsyncSession, paper_id: UUID
) -> None:
    """Same agreement assertion as ``test_paper_page_status.py``: for every analyze sub-step, the
    API's per-output entry and the sub-step's ``is_current`` must agree
    (``stale == (exists and not is_current)``)."""
    detail = await _detail(client, paper_id)
    outputs = _by_name(detail)
    prompts = await active_prompts(db)
    reader = await make_reader(db)
    substeps: dict[str, Any] = {
        "type": ClassifyTypeSubstep(prompts=prompts, settings_reader=reader),
        "summary": SummarizeSubstep(prompts=prompts, settings_reader=reader),
        "citation_types": ClassifyCitationsSubstep(),
        "artifacts": ExtractArtifactsSubstep(),
        "embeddings": EmbedSubstep(settings_reader=reader),
    }
    llm = FakeLlmClient()
    for name, substep in substeps.items():
        is_current = await substep.is_current(make_analysis_ctx(db, paper_id, llm))
        output = outputs[name]
        assert output.stale == (output.exists and not is_current), (
            f"output {name!r}: API says exists={output.exists} stale={output.stale}, "
            f"but sub-step is_current={is_current}"
        )


async def test_needs_pdf_paper_abstract_basis_is_current_and_exposed(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """Parked paper classified from the abstract (what the pdf_search hook writes): the API
    exposes ``basis: "abstract"`` and the type output is current (not stale in the UI)."""
    paper = await make_paper(
        db, abstract=LONG_ABSTRACT, status=PaperStatus.NEEDS_PDF, pdf_status=PdfStatus.NOT_FOUND
    )
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    substep = await build_substep(db)
    await substep.run_from_abstract(make_analysis_ctx(db, paper.id, llm))

    detail = await _detail(client, paper.id)

    assert detail.classification is not None
    assert detail.classification.source == ClassificationSource.LLM
    assert detail.classification.basis == "abstract"
    assert detail.classification.primary.key == "opinion"
    type_output = _by_name(detail)["type"]
    assert type_output.exists and not type_output.stale and type_output.changed == []
    await _assert_api_and_substeps_agree(client, db, paper.id)


async def test_parsed_paper_with_abstract_row_is_stale_with_reason(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """PDF uploaded + parsed: the abstract-basis row is no longer current — the type output is
    stale with reason "classified from abstract" (a reprocess re-classifies from the full text),
    and the API still reports the stored basis."""
    paper = await make_paper(db, abstract=LONG_ABSTRACT)  # ready + pdf found by default
    await seed_parsed(db, paper)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    substep = await build_substep(db)
    await substep.run_from_abstract(make_analysis_ctx(db, paper.id, llm))

    detail = await _detail(client, paper.id)

    assert detail.classification is not None
    assert detail.classification.basis == "abstract"
    type_output = _by_name(detail)["type"]
    assert type_output.exists and type_output.stale
    assert "inputs" in [change.value for change in type_output.changed]
    assert type_output.reason is not None and "classified from abstract" in type_output.reason
    await _assert_api_and_substeps_agree(client, db, paper.id)


async def test_full_text_classification_exposes_full_text_basis(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """A parsed paper classified from the full text: ``basis: "full_text"``, type output current."""
    paper = await make_paper(db, abstract=LONG_ABSTRACT)
    await seed_parsed(db, paper)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("method")})
    substep = await build_substep(db)
    await substep.run(make_analysis_ctx(db, paper.id, llm))  # full-text path

    detail = await _detail(client, paper.id)

    assert detail.classification is not None
    assert detail.classification.basis == "full_text"
    type_output = _by_name(detail)["type"]
    assert type_output.exists and not type_output.stale
    await _assert_api_and_substeps_agree(client, db, paper.id)


async def test_human_override_has_no_basis(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """Human overrides are never touched by the basis logic: their rows carry no prompt version,
    so ``basis`` is null and the source is ``human``."""
    paper = await make_paper(db, abstract=LONG_ABSTRACT)
    review = (
        await db.execute(
            select(PaperType).where(PaperType.key == "review", PaperType.active.is_(True))
        )
    ).scalar_one()
    await make_classification(
        db, paper, review, source=ClassificationSource.HUMAN, prompt_version=None
    )

    detail = await _detail(client, paper.id)

    assert detail.classification is not None
    assert detail.classification.source == ClassificationSource.HUMAN
    assert detail.classification.basis is None
    assert detail.classification.primary.key == "review"
    # The human row is not stale (human rows are never marked stale).
    assert detail.classification.stale is False
    human_row = (
        await db.execute(
            select(PaperClassification).where(
                PaperClassification.paper_id == paper.id,
                PaperClassification.source == ClassificationSource.HUMAN,
            )
        )
    ).scalar_one()
    assert human_row.prompt_version is None
