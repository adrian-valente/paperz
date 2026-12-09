"""summary staleness keyed on the paper's own types (sprint 3, design §6.5b).

The ``summarize`` prompt renders only the paper's effective primary type's
``summary_instructions`` / ``summary_schema`` plus its secondary types' ``secondary_fields`` —
never the rest of the taxonomy — so a summary goes stale only when the summarize prompt
template, the model, or the version of one of the paper's **own** types moves. The currency rule
(:func:`paperz.pipeline.steps.analyze.currency.analysis_output_staleness`) compares only the
relevant entries of the stored composite ``prompt_version`` (its primary type plus the effective
classification's secondary types) against the active versions; entries of the string that belong
to other types are ignored, so an old row whose string carries the whole taxonomy map compares
correctly — adding an unrelated type (e.g. the new ``experiment`` type) leaves summaries current,
while the ``classify_type`` output (whose prompt renders the whole taxonomy) does go stale.

Rule-level tests run the real sub-steps against the rolled-back ``db_session`` with the
``FakeLlmClient`` (no network, no real LLM). The agreement tests drive the API's
``analysis_outputs`` and the sub-steps' ``is_current`` through the same scenarios, extending the
``test_paper_page_status.py`` agreement pattern: the two must agree in every scenario.
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models, set_llm_model
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, LlmTask
from paperz.contracts.llm import PromptTemplate as ContractPromptTemplate
from paperz.llm.defaults import ensure_defaults
from paperz.llm.prompts import prompt_version
from paperz.models.analysis import PaperClassification, PaperType, Summary
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.common import (
    latest_summary,
    load_active_paper_types,
    paper_type_versions,
)
from paperz.pipeline.steps.analyze.currency import (
    OutputChange,
    analysis_output_staleness,
    prompt_version_entries,
    session_active_template,
    summary_relevant_type_versions,
)
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep
from paperz.schemas.papers import PaperDetail
from tests.test_abstract_basis_support import (
    active_prompts,
    classify_responder,
    make_analysis_ctx,
    make_llm,
    make_reader,
    seed_parsed,
)
from tests.test_api_analysis_support import (
    make_classification,
    make_paper,
    make_paper_type,
    make_prompt,
    make_summary,
)
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_paper_page_status import _assert_api_and_substeps_agree, _by_name, _detail

pytestmark = pytest.mark.db


# --------------------------------------------------------------------------- pure helpers
# ---------------------------------------------------------------------------


def test_summary_relevant_type_versions_reads_only_the_relevant_entries() -> None:
    """Old whole-map strings: only the paper's own entries are picked up. New relevant-only
    strings: read as they are. Degenerate strings (no entries): fall back to the row's recorded
    ``paper_type_version`` / the referenced secondary rows' versions."""
    old_map = (
        "summarize@v1|paper_types:experiment@v1|paper_types:method@v1"
        "|paper_types:observation@v2|paper_types:theory@v1"
    )
    assert summary_relevant_type_versions(
        old_map,
        primary_key="method",
        primary_type_version=1,
        secondary_type_versions={"observation": 2},
    ) == {"paper_types:method": 1, "paper_types:observation": 2}
    new_format = "summarize@v2|paper_types:method@v3|paper_types:observation@v1"
    assert summary_relevant_type_versions(
        new_format,
        primary_key="method",
        primary_type_version=1,
        secondary_type_versions={"observation": 1},
    ) == {"paper_types:method": 3, "paper_types:observation": 1}
    assert summary_relevant_type_versions(
        "v1",
        primary_key="method",
        primary_type_version=4,
        secondary_type_versions={"observation": 2},
    ) == {"paper_types:method": 4, "paper_types:observation": 2}
    assert (
        summary_relevant_type_versions(
            None, primary_key="method", primary_type_version=None, secondary_type_versions={}
        )
        == {}
    )


# ------------------------------------------------------------------------- rule-level (db_session)
# -------------------------------------------------------------------------


async def _type_by_key(db_session: AsyncSession, key: str) -> PaperType:
    return (
        await db_session.execute(
            select(PaperType).where(PaperType.key == key, PaperType.active.is_(True))
        )
    ).scalar_one()


async def _add_type(db_session: AsyncSession, key: str) -> PaperType:
    """A brand-new active type (what the admin PUT on a new key does)."""
    row = PaperType(
        key=key,
        name=key.replace("_", " ").title(),
        description=f"{key} paper",
        summary_instructions=f"Summarize as a {key} paper.",
        secondary_fields=[],
        active=True,
        version=1,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _bump_type(db_session: AsyncSession, key: str) -> PaperType:
    """An edit of an existing type (what the admin PUT on a known key does): the active row is
    deactivated and the next version inserted as active."""
    row = await _type_by_key(db_session, key)
    row.active = False
    new = PaperType(
        key=row.key,
        name=row.name,
        description=f"{row.description or ''} (edited)",
        summary_schema=row.summary_schema,
        summary_instructions=row.summary_instructions,
        secondary_fields=list(row.secondary_fields),
        active=True,
        version=row.version + 1,
    )
    db_session.add(new)
    await db_session.flush()
    return new


async def _analyzed_paper(
    db_session: AsyncSession, primary: str = "method", secondary: tuple[str, ...] = ()
) -> Paper:
    """A parsed paper classified + summarized by the real sub-steps with the LLM fake."""
    await ensure_defaults(db_session)
    paper = await make_paper(db_session, title="T37 rule paper")
    await seed_parsed(db_session, paper)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder(primary, secondary)})
    prompts = await active_prompts(db_session)
    reader = await make_reader(db_session)
    ctx = make_analysis_ctx(db_session, paper.id, llm)
    await ClassifyTypeSubstep(prompts=prompts, settings_reader=reader).run(ctx)
    await SummarizeSubstep(prompts=prompts, settings_reader=reader).run(ctx)
    return paper


async def _state(db_session: AsyncSession, paper_id: UUID, substep: AnalysisSubstepName) -> Any:
    states = await analysis_output_staleness(db_session, paper_id, substeps=(substep,))
    assert len(states) == 1
    return states[0]


async def _summary_state(db_session: AsyncSession, paper_id: UUID) -> Any:
    return await _state(db_session, paper_id, AnalysisSubstepName.SUMMARIZE)


async def test_substep_records_only_the_paper_own_type_entries(db_session: AsyncSession) -> None:
    paper = await _analyzed_paper(db_session, primary="method", secondary=("observation",))
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None
    entries = prompt_version_entries(summary.prompt_version)
    # only the paper's own types are in the composite version — not the other active types
    assert entries == {"paper_types:method": 1, "paper_types:observation": 1}
    assert summary.prompt_version is not None and summary.prompt_version.startswith("summarize@v")
    state = await _summary_state(db_session, paper.id)
    assert state.exists and state.current
    assert state.changed == () and state.reason is None


async def test_adding_an_unrelated_type_leaves_the_summary_current(
    db_session: AsyncSession,
) -> None:
    """The live case: the ``experiment`` type was added and every summary went stale. Now only
    the classify_type output (whole-taxonomy prompt) reacts to the new type."""
    paper = await _analyzed_paper(db_session, secondary=("observation",))
    await _add_type(db_session, "custom")

    state = await _summary_state(db_session, paper.id)
    assert state.exists and state.current
    assert state.changed == () and state.reason is None
    # ...while the classification, whose prompt renders the whole taxonomy, is out of date
    type_state = await _state(db_session, paper.id, AnalysisSubstepName.CLASSIFY_TYPE)
    assert type_state.exists and not type_state.current
    assert OutputChange.TAXONOMY in type_state.changed


async def test_editing_an_unrelated_type_leaves_the_summary_current(
    db_session: AsyncSession,
) -> None:
    paper = await _analyzed_paper(db_session, primary="method", secondary=("observation",))
    await _bump_type(db_session, "theory")  # not one of the paper's types

    state = await _summary_state(db_session, paper.id)
    assert state.current and state.reason is None
    type_state = await _state(db_session, paper.id, AnalysisSubstepName.CLASSIFY_TYPE)
    assert not type_state.current


async def test_editing_the_primary_type_marks_the_summary_stale_with_named_reason(
    db_session: AsyncSession,
) -> None:
    paper = await _analyzed_paper(db_session, primary="method")
    await _bump_type(db_session, "method")

    state = await _summary_state(db_session, paper.id)
    assert state.exists and not state.current
    assert OutputChange.TAXONOMY in state.changed
    assert state.reason is not None and "paper type method v1 → v2" in state.reason


async def test_editing_a_secondary_type_marks_the_summary_stale_with_named_reason(
    db_session: AsyncSession,
) -> None:
    paper = await _analyzed_paper(db_session, primary="method", secondary=("observation",))
    await _bump_type(db_session, "observation")

    state = await _summary_state(db_session, paper.id)
    assert state.exists and not state.current
    assert OutputChange.TAXONOMY in state.changed
    assert state.reason is not None and "paper type observation v1 → v2" in state.reason


async def test_human_override_to_a_different_type_marks_the_summary_stale(
    db_session: AsyncSession,
) -> None:
    paper = await _analyzed_paper(db_session, primary="method")
    observation = await _type_by_key(db_session, "observation")
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=observation.id,
            source=ClassificationSource.HUMAN,
        )
    )
    await db_session.flush()

    state = await _summary_state(db_session, paper.id)
    assert state.exists and not state.current
    assert OutputChange.INPUTS in state.changed
    assert state.reason is not None and "paper type method → observation" in state.reason


async def test_old_whole_map_prompt_version_compares_correctly(db_session: AsyncSession) -> None:
    """Backward compatibility: a summary written before T37 carries the whole taxonomy map in
    its stored ``prompt_version``. It stays current while its own types did not change — even
    after an unrelated type is added (its entry is simply absent from the stored string) — and
    goes stale, with the type named, when one of its own types is edited."""
    paper = await _analyzed_paper(db_session, secondary=("observation",))
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None
    template = await session_active_template(db_session, LlmTask.SUMMARIZE)
    all_types = await load_active_paper_types(db_session)
    summary.prompt_version = prompt_version(
        LlmTask.SUMMARIZE, template, paper_type_versions(all_types)
    )
    await db_session.flush()
    assert "paper_types:theory@v1" in (summary.prompt_version or "")  # the whole map, old format

    state = await _summary_state(db_session, paper.id)
    assert state.current and state.reason is None

    await _add_type(db_session, "custom")  # the deploy case: a new type appears
    state = await _summary_state(db_session, paper.id)
    assert state.current and state.reason is None

    await _bump_type(db_session, "method")
    state = await _summary_state(db_session, paper.id)
    assert not state.current
    assert state.reason is not None and "paper type method v1 → v2" in state.reason


async def test_degenerate_stored_string_falls_back_to_paper_type_version(
    db_session: AsyncSession,
) -> None:
    """A stored string without taxonomy entries (e.g. ``"v1"``) compares through the row's own
    ``paper_type_version`` column."""
    paper = await _analyzed_paper(db_session, primary="method")
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None
    summary.prompt_version = "v1"
    await db_session.flush()

    state = await _summary_state(db_session, paper.id)
    assert state.current and state.reason is None

    await _bump_type(db_session, "method")
    state = await _summary_state(db_session, paper.id)
    assert not state.current
    assert state.reason is not None and "paper type method v1 → v2" in state.reason


async def test_rerun_after_unrelated_edit_does_not_resummarize(db_session: AsyncSession) -> None:
    """The orchestrator's skip: after an unrelated taxonomy change the summarize sub-step is
    still current, so a re-run performs no LLM call for it."""
    paper = await _analyzed_paper(db_session, secondary=("observation",))
    prompts = await active_prompts(db_session)
    reader = await make_reader(db_session)
    substep = SummarizeSubstep(prompts=prompts, settings_reader=reader)
    assert await substep.is_current(make_analysis_ctx(db_session, paper.id, make_llm()))

    await _add_type(db_session, "custom")
    await _bump_type(db_session, "theory")

    llm = make_llm()
    assert await substep.is_current(make_analysis_ctx(db_session, paper.id, llm))
    assert llm.calls == []  # is_current never calls the LLM, and the step would skip


# ------------------------------------------------------------------- API + sub-step agreement
# ---------------------------------------------------------------------------


@pytest.fixture
async def clear_taxonomy(db: AsyncSession) -> None:
    """Start the API tests from empty taxonomy/template tables (the outer transaction rolls the
    delete back), like ``test_paper_page_status`` does."""
    for table in ("prompt_templates", "citation_types", "paper_types"):
        await db.execute(text(f"DELETE FROM {table}"))


def _composite(task: LlmTask, template_version: int, taxonomy: Mapping[str, int]) -> str:
    """The composite ``prompt_version`` :func:`paperz.llm.prompts.prompt_version` builds in the
    sub-steps."""
    return prompt_version(
        task,
        ContractPromptTemplate(task=task, version=template_version, system="s", user="u"),
        taxonomy,
    )


async def _api_paper_with_summary(
    db: AsyncSession, *, new_format: bool = False
) -> tuple[Paper, PaperType, PaperType, PaperType, Summary]:
    """A paper classified as method (secondary observation) with a current summary whose stored
    ``prompt_version`` is the **old whole-map format** (or the new relevant-only format when
    ``new_format``), plus an unrelated active type ``theory``."""
    paper = await make_paper(db, title="T37 API paper")
    method = await make_paper_type(db, "method", version=1)
    observation = await make_paper_type(db, "observation", version=1)
    theory = await make_paper_type(db, "theory", version=1)
    models = await get_llm_models(db)
    pt_versions = paper_type_versions([method, observation, theory])
    await make_classification(
        db,
        paper,
        method,
        secondary=[observation],
        paper_type_version=1,
        prompt_version=_composite(LlmTask.CLASSIFY_TYPE, 1, pt_versions),
        model=models[LlmTask.CLASSIFY_TYPE],
    )
    summary_pv = (
        _composite(LlmTask.SUMMARIZE, 1, {"paper_types:method": 1, "paper_types:observation": 1})
        if new_format
        else _composite(LlmTask.SUMMARIZE, 1, pt_versions)
    )
    summary = await make_summary(db, paper, method, paper_type_version=1, prompt_version=summary_pv)
    summary.model = models[LlmTask.SUMMARIZE]
    await db.flush()
    return paper, method, observation, theory, summary


@pytest.mark.parametrize(
    "scenario",
    [
        "all_current",
        "new_format_current",
        "unrelated_type_added",
        "unrelated_type_edited",
        "primary_type_edited",
        "new_format_primary_edited",
        "secondary_type_edited",
        "human_override",
        "summarize_prompt_bump",
        "model_change",
    ],
)
async def test_t37_api_and_substep_is_current_agree(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, clear_taxonomy: None, scenario: str
) -> None:
    """Every scenario: the API's ``analysis_outputs`` entry for the summary and the summarize
    sub-step's ``is_current`` (the same shared rule) must agree — and the summary's staleness must
    key on the paper's own types only."""
    new_format = scenario.startswith("new_format")
    paper, method, observation, theory, _summary = await _api_paper_with_summary(
        db, new_format=new_format
    )
    if scenario == "unrelated_type_added":
        await make_paper_type(db, "custom", version=1)
    elif scenario == "unrelated_type_edited":
        theory.active = False
        await make_paper_type(db, "theory", version=2)
    elif scenario in ("primary_type_edited", "new_format_primary_edited"):
        method.active = False
        await make_paper_type(db, "method", version=2)
    elif scenario == "secondary_type_edited":
        observation.active = False
        await make_paper_type(db, "observation", version=2)
    elif scenario == "human_override":
        db.add(
            PaperClassification(
                paper_id=paper.id,
                primary_type_id=observation.id,
                source=ClassificationSource.HUMAN,
            )
        )
    elif scenario == "summarize_prompt_bump":
        await make_prompt(db, LlmTask.SUMMARIZE, version=2, active=True)
    elif scenario == "model_change":
        await set_llm_model(db, LlmTask.SUMMARIZE, "mistral/mistral-small-latest")
    await db.flush()

    # the agreement assertion of test_paper_page_status, for all five outputs
    await _assert_api_and_substeps_agree(client, db, paper.id)

    detail: PaperDetail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    summary_out = outputs["summary"]
    assert summary_out.exists is True
    if scenario in ("all_current", "new_format_current"):
        assert summary_out.stale is False and summary_out.reason is None
    elif scenario in ("unrelated_type_added", "unrelated_type_edited"):
        # an unrelated taxonomy change leaves the summary current ...
        assert summary_out.stale is False and summary_out.reason is None
        # ... but not the classification (its prompt renders the whole taxonomy)
        assert outputs["type"].stale is True
    elif scenario in ("primary_type_edited", "new_format_primary_edited"):
        assert summary_out.stale is True
        assert "taxonomy" in [c.value for c in summary_out.changed]
        assert summary_out.reason is not None and "paper type method v1 → v2" in summary_out.reason
    elif scenario == "secondary_type_edited":
        assert summary_out.stale is True
        assert (
            summary_out.reason is not None
            and "paper type observation v1 → v2" in summary_out.reason
        )
    elif scenario == "human_override":
        assert summary_out.stale is True
        assert "inputs" in [c.value for c in summary_out.changed]
        assert (
            summary_out.reason is not None
            and "paper type method → observation" in summary_out.reason
        )
    elif scenario == "summarize_prompt_bump":
        assert summary_out.stale is True
        assert "prompt" in [c.value for c in summary_out.changed]
        assert summary_out.reason is not None and "prompt v1 → v2" in summary_out.reason
    elif scenario == "model_change":
        assert summary_out.stale is True
        assert "model" in [c.value for c in summary_out.changed]
