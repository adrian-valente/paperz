"""Tests for the basis encoding in the composite ``prompt_version`` and the currency rule.

The classification basis rides in the stored composite ``prompt_version`` as a ``|basis=abstract``
part (no schema migration): :func:`~paperz.pipeline.steps.analyze.currency.with_basis` /
:func:`~paperz.pipeline.steps.analyze.currency.basis_of_prompt_version` are the codec, and the
existing parsers (``prompt_version_template`` / ``prompt_version_entries``) must ignore the part.
The currency rule (:func:`analysis_output_staleness`, the single implementation) then treats:

- a ``needs_pdf`` paper with an abstract-basis classification at the current prompt/taxonomy/model
 as **current**;
- a paper that is not parked (e.g. parsed after a PDF upload) but only has an abstract-basis
 classification as **not current**, with the reason "classified from abstract".
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask, PaperStatus, PdfStatus
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperType
from paperz.pipeline.steps.analyze.currency import (
    OutputChange,
    analysis_output_staleness,
    basis_of_prompt_version,
    prompt_version_entries,
    prompt_version_template,
    with_basis,
)
from paperz.schemas.analysis import ClassificationBasis
from tests.test_abstract_basis_support import (
    build_substep,
    classify_responder,
    make_analysis_ctx,
    make_llm,
    make_needs_pdf_paper,
    seed_parsed,
)

pytestmark = pytest.mark.db


def test_basis_codec_roundtrip() -> None:
    plain = "classify_type@v2|paper_types:method@v1|paper_types:opinion@v1"
    abstract = with_basis(plain, ClassificationBasis.ABSTRACT)
    assert abstract == plain + "|basis=abstract"
    assert with_basis(plain, ClassificationBasis.FULL_TEXT) == plain  # full text carries no part
    assert basis_of_prompt_version(abstract) is ClassificationBasis.ABSTRACT
    assert basis_of_prompt_version(plain) is ClassificationBasis.FULL_TEXT  # pre-U2 rows
    assert basis_of_prompt_version(None) is None
    assert basis_of_prompt_version("") is None
    # The existing parsers ignore the basis part.
    assert prompt_version_template(abstract) == 2
    assert prompt_version_entries(abstract) == {"paper_types:method": 1, "paper_types:opinion": 1}
    assert prompt_version_entries(plain) == prompt_version_entries(abstract)


async def test_needs_pdf_abstract_row_is_current(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    substep = await build_substep(db_session)
    await substep.run_from_abstract(make_analysis_ctx(db_session, paper.id, llm))

    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
    )
    assert len(states) == 1
    state = states[0]
    assert state.exists and state.current
    assert state.changed == () and state.reason is None
    # ...and the sub-step's own is_current agrees (it delegates to the same rule).
    assert await substep.is_current(make_analysis_ctx(db_session, paper.id, llm))


async def test_abstract_row_on_unparked_paper_is_not_current(db_session: AsyncSession) -> None:
    """A paper that has parsed text (e.g. after a PDF upload + parse) but only an abstract-basis
    classification is out of date: the next analyze run re-classifies from the full text."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    substep = await build_substep(db_session)
    await substep.run_from_abstract(make_analysis_ctx(db_session, paper.id, llm))

    # PDF uploaded and parsed; the paper is no longer parked.
    await seed_parsed(db_session, paper)
    paper.status = PaperStatus.READY
    paper.pdf_status = PdfStatus.UPLOADED
    await db_session.flush()

    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
    )
    state = states[0]
    assert state.exists and not state.current
    assert OutputChange.INPUTS in state.changed
    assert state.reason is not None and "classified from abstract" in state.reason
    assert not await substep.is_current(make_analysis_ctx(db_session, paper.id, llm))


async def test_full_text_row_on_parsed_paper_is_current(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    await seed_parsed(db_session, paper)
    paper.status = PaperStatus.READY
    paper.pdf_status = PdfStatus.UPLOADED
    await db_session.flush()
    llm = make_llm()
    substep = await build_substep(db_session)

    await substep.run(make_analysis_ctx(db_session, paper.id, llm))  # full-text path

    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
    )
    assert states[0].exists and states[0].current
    opinion_or_method = (
        (await db_session.execute(select(PaperType).where(PaperType.active.is_(True))))
        .scalars()
        .first()
    )
    assert opinion_or_method is not None
    assert await substep.is_current(make_analysis_ctx(db_session, paper.id, llm))
