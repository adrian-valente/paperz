"""PP polish round: the paper page's live queue status and per-output staleness.

Queue states on ``GET /api/v1/papers/{id}`` (``PaperDetail.queue``): a queued item with its
1-based claim position, a running item with ``current_step``, a parked item, and — new in this
round — the most recent ``failed`` item with its ``last_error`` (so the page can show
"Failed: <error>" with a retry). An open item wins over a failed one.

Per-output staleness (``PaperDetail.analysis_outputs``): one entry per ``analyze`` sub-step
(type, summary, citation types, artifacts, embeddings), computed by the shared rule in
``pipeline.steps.analyze.common.analysis_output_staleness`` (the same comparisons the sub-steps'
``is_current`` make). The tests drive the inputs the way the admin edits do: a prompt-template
version bump marks only the outputs of that task stale, a taxonomy version bump marks the
dependent outputs, a model change marks the task's outputs, new artifact candidates and a newer
summary behind the embedding mark the input-driven outputs.

Same fixture pattern as ``test_api_papers_analysis.py``: routes' session overridden to the ``db``
fixture (rolled back after each test), taxonomy tables cleared per test.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models, set_llm_model
from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ArtifactKind, LlmTask, PaperStatus, QueueItemState, SourceName
from paperz.contracts.fakes import FakeLlmClient, InMemoryPromptRepo
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.contracts.llm import PromptTemplate as ContractPromptTemplate
from paperz.contracts.pipeline import StepName
from paperz.llm.defaults import DEFAULT_PROMPT_TEMPLATES
from paperz.llm.prompts import prompt_version
from paperz.llm.settings import LlmRuntimeSettings
from paperz.models.analysis import Summary
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.pipeline.steps.analyze.extract_artifacts import ExtractArtifactsSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep
from paperz.schemas.analysis import AnalysisOutputOut
from paperz.schemas.papers import PaperDetail
from tests.test_api_analysis_support import (
    make_artifact,
    make_citation,
    make_citation_classification,
    make_citation_type,
    make_classification,
    make_paper,
    make_paper_type,
    make_prompt,
    make_queue_item,
    make_summary,
)
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
async def _clear_seeded_taxonomy(db: AsyncSession) -> None:
    """T17's migration 0008 seeds version-1 active rows into ``paper_types`` / ``citation_types``
    / ``prompt_templates``. These tests create their own rows, so each test starts from empty
    tables (the outer transaction rolls the delete back)."""
    for table in ("prompt_templates", "citation_types", "paper_types"):
        await db.execute(text(f"DELETE FROM {table}"))


def _composite(task: LlmTask, template_version: int, taxonomy: dict[str, int]) -> str:
    """The composite ``prompt_version`` a stored output row must carry to be current: the same
    string :func:`paperz.llm.prompts.prompt_version` builds in the sub-steps."""
    return prompt_version(
        task,
        ContractPromptTemplate(task=task, version=template_version, system="s", user="u"),
        taxonomy,
    )


async def _fully_current_paper(db: AsyncSession) -> tuple[Any, ...]:
    """A paper whose five analysis outputs are all current (nothing stale), plus the handles a
    test needs to move one input at a time."""
    paper = await make_paper(db, embedding=[0.0] * EMBEDDING_DIM, embedding_summary_version=1)
    method = await make_paper_type(db, "method", version=1)
    uses_method = await make_citation_type(db, "uses_method", version=1)
    models = await get_llm_models(db)
    paper.embedding_model = models[LlmTask.EMBED]
    pt_versions = {f"paper_types:{method.key}": method.version}
    ct_versions = {f"citation_types:{uses_method.key}": uses_method.version}
    classification = await make_classification(
        db,
        paper,
        method,
        paper_type_version=method.version,
        prompt_version=_composite(LlmTask.CLASSIFY_TYPE, 1, pt_versions),
        model=models[LlmTask.CLASSIFY_TYPE],
    )
    summary = await make_summary(
        db,
        paper,
        method,
        version=1,
        paper_type_version=method.version,
        prompt_version=_composite(LlmTask.SUMMARIZE, 1, pt_versions),
    )
    summary.model = models[LlmTask.SUMMARIZE]
    cited = await make_paper(db, title="Cited paper")
    citation = await make_citation(db, paper, cited)
    cit_class = await make_citation_classification(
        db,
        citation,
        uses_method,
        citation_type_version=uses_method.version,
        prompt_version=_composite(LlmTask.CLASSIFY_CITATIONS, 1, ct_versions),
    )
    cit_class.model = models[LlmTask.CLASSIFY_CITATIONS]
    await make_artifact(
        db,
        paper,
        ArtifactKind.CODE,
        url="https://github.com/x/y",
        source=SourceName.REGEX_EXTRACTED,
        label="https://github.com/x/y",
    )
    await make_artifact(
        db,
        paper,
        ArtifactKind.CODE,
        url="https://github.com/x/y",
        source=SourceName.LLM_EXTRACTED,
        label="repo",
    )
    # the one labelling (0022): current when model, prompt version and version match
    from paperz.labels.settings import load_labelling
    from paperz.models.labels import PaperLabeling
    from paperz.pipeline.steps.analyze.currency import session_prompt_version

    labelling = await load_labelling(db)
    db.add(
        PaperLabeling(
            paper_id=paper.id,
            model=models[LlmTask.LABEL_PAPER],
            prompt_version=await session_prompt_version(db, LlmTask.LABEL_PAPER),
            labelling_version=labelling.version,
        )
    )
    await db.flush()
    return paper, method, uses_method, classification, summary, citation, cit_class


async def _detail(client: httpx.AsyncClient, paper_id: UUID) -> PaperDetail:
    response = await client.get(f"/api/v1/papers/{paper_id}")
    assert response.status_code == 200
    return PaperDetail.model_validate(response.json())


def _by_name(detail: PaperDetail) -> dict[str, AnalysisOutputOut]:
    return {output.name.value: output for output in detail.analysis_outputs}


# --------------------------------------------------------------------------- queue states
# ---------------------------------------------------------------------------


async def test_queue_queued_reports_claim_position(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """Two queued papers: positions follow the dispatcher's claim order (priority DESC, depth
    ASC, FIFO), exactly what the paper page's "position N in the queue" shows."""
    first = await make_paper(db, title="High priority")
    second = await make_paper(db, title="Low priority")
    await make_queue_item(db, first, state=QueueItemState.QUEUED, priority=100)
    await make_queue_item(db, second, state=QueueItemState.QUEUED, priority=40)

    detail = await _detail(client, first.id)
    assert detail.queue is not None
    assert detail.queue.state is QueueItemState.QUEUED
    assert detail.queue.position == 1
    assert detail.queue.current_step is None
    detail = await _detail(client, second.id)
    assert detail.queue is not None
    assert detail.queue.state is QueueItemState.QUEUED
    assert detail.queue.position == 2


async def test_queue_running_reports_current_step_without_position(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db, status=PaperStatus.ANALYZING)
    item = await make_queue_item(
        db, paper, state=QueueItemState.RUNNING, current_step=StepName.ANALYZE, priority=80
    )
    item.started_at = datetime.now(UTC)
    await db.flush()
    detail = await _detail(client, paper.id)
    assert detail.queue is not None
    assert detail.queue.state is QueueItemState.RUNNING
    assert detail.queue.current_step == "analyze"
    assert detail.queue.position is None
    assert detail.queue.started_at is not None


async def test_queue_parked_is_reported(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db, status=PaperStatus.NEEDS_PDF)
    await make_queue_item(db, paper, state=QueueItemState.PARKED, priority=40)
    detail = await _detail(client, paper.id)
    assert detail.queue is not None
    assert detail.queue.state is QueueItemState.PARKED
    assert detail.queue.position is None
    assert detail.queue.current_step is None


async def test_queue_failed_item_is_reported_with_error_for_retry(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """New in this round: ``PaperDetail.queue`` used to cover only the open states, so a failed
    paper looked idle. The most recent failed item (with ``last_error``) is now included."""
    paper = await make_paper(db, status=PaperStatus.FAILED)
    item = await make_queue_item(db, paper, state=QueueItemState.FAILED, priority=40)
    item.last_error = "GROBID returned 500: corrupt PDF"
    await db.flush()
    detail = await _detail(client, paper.id)
    assert detail.queue is not None
    assert detail.queue.state is QueueItemState.FAILED
    assert detail.queue.item_id == item.id
    assert detail.queue.last_error == "GROBID returned 500: corrupt PDF"
    assert detail.queue.position is None


async def test_queue_open_item_wins_over_failed_and_done_only_is_none(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    failed = await make_queue_item(db, paper, state=QueueItemState.FAILED, priority=40)
    failed.last_error = "boom"
    running = await make_queue_item(
        db, paper, state=QueueItemState.RUNNING, current_step=StepName.PARSE, priority=40
    )
    await db.flush()
    detail = await _detail(client, paper.id)
    assert detail.queue is not None
    assert detail.queue.item_id == running.id

    idle = await make_paper(db, title="Idle")
    await make_queue_item(db, idle, state=QueueItemState.DONE)
    await db.flush()
    detail = await _detail(client, idle.id)
    assert detail.queue is None


# --------------------------------------------------------------------------- per-output staleness
# ---------------------------------------------------------------------------


async def test_analysis_outputs_all_current(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper, *_ = await _fully_current_paper(db)
    detail = await _detail(client, paper.id)
    assert [o.name.value for o in detail.analysis_outputs] == [
        "type",
        "summary",
        "labels",  # one labelling per paper (0022), current on this fixture
        "reference_checks",  # R6: vacuously current when no check is pending
        "citation_types",
        "artifacts",
        "embeddings",
    ]
    for output in detail.analysis_outputs:
        # Only the reference checks are unwritten here (vacuously current); the labelling row
        # exists on this fixture.
        assert output.exists is (output.name.value != "reference_checks")
        assert output.stale is False
        assert output.changed == []
        assert output.reason is None


async def test_analysis_outputs_missing_when_never_analyzed(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    detail = await _detail(client, paper.id)
    assert len(detail.analysis_outputs) == 7  # incl. sprint 3's labels and R6's reference_checks
    outputs = _by_name(detail)
    # versioned outputs that were never written report "missing" as the changed input
    for name in ("type", "summary", "embeddings"):
        assert outputs[name].exists is False
        assert outputs[name].stale is False  # missing is not stale
        assert [c.value for c in outputs[name].changed] == ["missing"]
    # the input-driven outputs are vacuously current when there is nothing to do (no
    # references, no artifact candidates): not stale, nothing changed
    for name in ("citation_types", "artifacts"):
        assert outputs[name].exists is False
        assert outputs[name].stale is False
        assert outputs[name].changed == []


async def test_summarize_prompt_bump_marks_only_the_summary_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The user's case: one prompt changed — only that output is out of date, with the reason
    naming the prompt version."""
    paper, *_ = await _fully_current_paper(db)
    await make_prompt(db, LlmTask.SUMMARIZE, version=2, active=True)
    await db.flush()

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["summary"].stale is True
    assert "prompt" in [c.value for c in outputs["summary"].changed]
    assert outputs["summary"].reason is not None and "prompt v1 → v2" in outputs["summary"].reason
    for name in ("type", "citation_types", "artifacts", "embeddings"):
        assert outputs[name].stale is False, name


async def test_paper_type_version_bump_marks_type_and_summary_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper, method, *_ = await _fully_current_paper(db)
    method.active = False
    await db.flush()
    v2 = await make_paper_type(db, "method", version=2, active=True)
    await db.flush()
    assert v2.version == 2

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    for name in ("type", "summary"):
        assert outputs[name].stale is True, name
        assert "taxonomy" in [c.value for c in outputs[name].changed]
    assert outputs["summary"].reason is not None
    assert "paper type method v1 → v2" in outputs["summary"].reason
    for name in ("citation_types", "artifacts", "embeddings"):
        assert outputs[name].stale is False, name


async def test_model_change_marks_only_that_tasks_output_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper, *_ = await _fully_current_paper(db)
    await set_llm_model(db, LlmTask.SUMMARIZE, "mistral/mistral-small-latest")
    await db.flush()

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["summary"].stale is True
    assert "model" in [c.value for c in outputs["summary"].changed]
    assert outputs["summary"].reason is not None and "model" in outputs["summary"].reason
    for name in ("type", "citation_types", "artifacts", "embeddings"):
        assert outputs[name].stale is False, name


async def test_citation_type_version_bump_marks_only_citation_types_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper, _method, uses_method, *_ = await _fully_current_paper(db)
    uses_method.active = False
    await db.flush()
    v2 = await make_citation_type(db, "uses_method", version=2, active=True)
    await db.flush()
    assert v2.version == 2

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["citation_types"].stale is True
    assert "taxonomy" in [c.value for c in outputs["citation_types"].changed]
    for name in ("type", "summary", "artifacts", "embeddings"):
        assert outputs[name].stale is False, name


async def test_uncovered_artifact_candidate_marks_artifacts_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """Artifacts carry no version columns, so their staleness is input-driven: a regex candidate
    the LLM pass never covered (e.g. re-created by a re-parse) is out of date."""
    paper, *_ = await _fully_current_paper(db)
    await make_artifact(
        db,
        paper,
        ArtifactKind.DATASET,
        url="https://doi.org/10.5281/zenodo.9999999",
        source=SourceName.REGEX_EXTRACTED,
        label="10.5281/zenodo.9999999",
    )
    await db.flush()

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["artifacts"].stale is True
    assert [c.value for c in outputs["artifacts"].changed] == ["inputs"]
    assert outputs["artifacts"].reason is not None and "candidate" in outputs["artifacts"].reason
    for name in ("type", "summary", "citation_types", "embeddings"):
        assert outputs[name].stale is False, name


async def test_newer_summary_marks_embeddings_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The paper embedding is computed from the latest summary's tldr: a newer summary (same
    prompt versions) makes the embedding out of date without touching the other outputs."""
    paper, method, *_ = await _fully_current_paper(db)
    models = await get_llm_models(db)
    pt_versions = {f"paper_types:{method.key}": method.version}
    db.add(
        Summary(
            paper_id=paper.id,
            version=2,
            primary_type_id=method.id,
            content={"problem": "p2"},
            tldr="Newer tldr.",
            model=models[LlmTask.SUMMARIZE],
            prompt_version=_composite(LlmTask.SUMMARIZE, 1, pt_versions),
            paper_type_version=method.version,
            stale=False,
        )
    )
    await db.flush()

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["embeddings"].stale is True
    assert "inputs" in [c.value for c in outputs["embeddings"].changed]
    assert outputs["embeddings"].reason is not None and "summary v1" in outputs["embeddings"].reason
    # the new summary itself is current; only the embedding behind it is out of date
    assert outputs["summary"].stale is False
    for name in ("type", "citation_types", "artifacts"):
        assert outputs[name].stale is False, name


async def test_embedding_model_change_marks_embeddings_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper, *_ = await _fully_current_paper(db)
    await set_llm_model(db, LlmTask.EMBED, "mistral/mistral-embed-v2")
    await db.flush()

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["embeddings"].stale is True
    assert "model" in [c.value for c in outputs["embeddings"].changed]


async def test_unclassified_reference_makes_citation_types_stale_with_missing_reason(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """One classified edge and one without rows: the output exists and is out of date (the
    sub-step would redo it), and the reason names the unclassified references."""
    paper, *_ = await _fully_current_paper(db)
    other = await make_paper(db, title="Another cited paper")
    await make_citation(db, paper, other)
    await db.flush()

    detail = await _detail(client, paper.id)
    outputs = _by_name(detail)
    assert outputs["citation_types"].exists is True
    assert outputs["citation_types"].stale is True
    assert "missing" in [c.value for c in outputs["citation_types"].changed]
    assert outputs["citation_types"].reason is not None
    assert "not classified yet" in outputs["citation_types"].reason


# --------------------------------------------------------------------------- agreement
# ---------------------------------------------------------------------------


class _StaticReader:
    """A ``SettingsReader`` over a fixed models mapping (mirrors the ``llm.models`` setting)."""

    def __init__(self, models: dict[LlmTask, str]) -> None:
        self._models = models

    async def load(self) -> LlmRuntimeSettings:
        return LlmRuntimeSettings(models=self._models)


async def _active_contract_templates(db: AsyncSession) -> list[ContractPromptTemplate]:
    """The DB's active ``prompt_templates`` rows as contract templates, with the shipped T17
    defaults for tasks that have no active row (the same fallback the session loader uses)."""
    from paperz.models.llm import PromptTemplate as PromptTemplateRow

    rows = (
        (await db.execute(select(PromptTemplateRow).where(PromptTemplateRow.active.is_(True))))
        .scalars()
        .all()
    )
    by_task = {
        row.task: ContractPromptTemplate(
            task=row.task, version=row.version, system=row.system, user=row.user
        )
        for row in rows
    }
    for template in DEFAULT_PROMPT_TEMPLATES:
        by_task.setdefault(template.task, template)
    return list(by_task.values())


async def _assert_api_and_substeps_agree(
    client: httpx.AsyncClient, db: AsyncSession, paper_id: UUID
) -> None:
    """For every analyze sub-step, the API's per-output entry and the sub-step's own ``is_current``
    must agree: ``stale == (exists and not is_current)`` — i.e. the paper page marks exactly the
    outputs a reprocess would redo."""
    detail = await _detail(client, paper_id)
    outputs = _by_name(detail)
    models = await get_llm_models(db)
    prompts = InMemoryPromptRepo(await _active_contract_templates(db))
    reader = _StaticReader(dict(models))
    substeps: dict[str, Any] = {
        "type": ClassifyTypeSubstep(prompts=prompts, settings_reader=reader),
        "summary": SummarizeSubstep(prompts=prompts, settings_reader=reader),
        "citation_types": ClassifyCitationsSubstep(),
        "artifacts": ExtractArtifactsSubstep(),
        "embeddings": EmbedSubstep(settings_reader=reader),
    }

    async def publish(event: Any) -> None:
        return None

    ctx = AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid4(),
        session=db,
        llm=FakeLlmClient(),
        publish=publish,
    )
    for name, substep in substeps.items():
        is_current = await substep.is_current(ctx)
        output = outputs[name]
        assert output.stale == (output.exists and not is_current), (
            f"output {name!r}: API says exists={output.exists} stale={output.stale}, "
            f"but sub-step is_current={is_current}"
        )


@pytest.mark.parametrize(
    "scenario",
    [
        "all_current",
        "summarize_prompt_bump",
        "paper_type_bump",
        "model_change",
        "citation_type_bump",
        "uncovered_artifact_candidate",
        "newer_summary",
        "never_analyzed",
    ],
)
async def test_api_per_output_staleness_agrees_with_substep_is_current(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, scenario: str
) -> None:
    """Several scenarios: after each input change, the API's ``analysis_outputs`` and the
    analyze sub-steps' ``is_current`` (now delegating to the same shared rule in
    ``analyze/currency.py``) must agree for all five outputs."""
    if scenario == "never_analyzed":
        paper = await make_paper(db)
    else:
        paper, method, uses_method, *_ = await _fully_current_paper(db)
        if scenario == "summarize_prompt_bump":
            await make_prompt(db, LlmTask.SUMMARIZE, version=2, active=True)
        elif scenario == "paper_type_bump":
            method.active = False
            await db.flush()
            await make_paper_type(db, "method", version=2, active=True)
        elif scenario == "model_change":
            await set_llm_model(db, LlmTask.SUMMARIZE, "mistral/mistral-small-latest")
        elif scenario == "citation_type_bump":
            uses_method.active = False
            await db.flush()
            await make_citation_type(db, "uses_method", version=2, active=True)
        elif scenario == "uncovered_artifact_candidate":
            await make_artifact(
                db,
                paper,
                ArtifactKind.DATASET,
                url="https://doi.org/10.5281/zenodo.9999999",
                source=SourceName.REGEX_EXTRACTED,
                label="10.5281/zenodo.9999999",
            )
        elif scenario == "newer_summary":
            pt_versions = {f"paper_types:{method.key}": method.version}
            models = await get_llm_models(db)
            db.add(
                Summary(
                    paper_id=paper.id,
                    version=2,
                    primary_type_id=method.id,
                    content={"problem": "p2"},
                    tldr="Newer tldr.",
                    model=models[LlmTask.SUMMARIZE],
                    prompt_version=_composite(LlmTask.SUMMARIZE, 1, pt_versions),
                    paper_type_version=method.version,
                    stale=False,
                )
            )
        await db.flush()

    await _assert_api_and_substeps_agree(client, db, paper.id)

    # sanity: the scenarios really do move at least one output (except the two baseline ones)
    if scenario not in ("all_current", "never_analyzed"):
        detail = await _detail(client, paper.id)
        assert any(o.stale for o in detail.analysis_outputs), scenario
