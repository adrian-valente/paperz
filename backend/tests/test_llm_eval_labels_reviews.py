"""Tests for the labels-and-reviews section of the eval harness.

``paperz.devtools.llm_eval.run_eval`` with ``labels_reviews=True`` runs the shipped label/review
prompts over the eval papers with ``FakeLlmClient`` (never a real provider): ``label_paper`` per
paper against a fixed fake vocabulary, one ``label_dedup`` check, a ``review_update`` first
build, and a one-cluster ``review_notes`` → ``review_rebuild`` rebuild — all written into the
report. The
review prompts sent to the fake must cite exactly the eval papers' citation keys.
"""

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import BaseModel

from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import FakeLlmClient, LlmResponder
from paperz.contracts.llm import LlmMessage
from paperz.devtools.llm_eval import (
    DEFAULT_TAXONOMY,
    EvalEdge,
    EvalPaper,
    EvalSection,
    run_eval,
)
from paperz.llm.defaults import ALL_DEFAULT_TEMPLATES_BY_TASK
from paperz.schemas.llm_outputs_labels import (
    ExistingLabelAssignment,
    LabelDedupOutput,
    LabelPaperOutput,
    ProposedNewLabel,
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)

CITATION_RE = re.compile(r"\[@([^\]]+)\]")


def _fake_llm() -> FakeLlmClient:
    def classify_type_responder(
        messages: Sequence[LlmMessage], model: type[BaseModel]
    ) -> BaseModel:
        return model.model_validate(
            {
                "primary_type": "method",
                "secondary_types": [],
                "confidence": 0.9,
                "rationale": "The abstract says 'we propose'.",
            }
        )

    def summarize_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        fields_model = cast(Any, model.model_fields["fields"].annotation)
        fields: dict[str, Any] = {name: None for name in fields_model.model_fields}
        first = next(iter(fields_model.model_fields))
        fields[first] = "filled"
        return model.model_validate(
            {"tldr": "A toy tldr.", "contributions": ["c1"], "fields": fields}
        )

    def citations_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        edge_ids = re.findall(r"edge_id: (\S+)", messages[-1]["content"])
        return model.model_validate(
            {
                "edges": [
                    {
                        "edge_id": edge_id,
                        "types": ["uses_method"],
                        "confidence": 0.8,
                        "rationale": "context",
                    }
                    for edge_id in edge_ids
                ]
            }
        )

    def artifacts_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        return model.model_validate(
            {
                "artifacts": [
                    {
                        "reference": "https://github.com/org/toy",
                        "kind": "code",
                        "label": "toy",
                        "rationale": "The methods say so.",
                    }
                ]
            }
        )

    label_paper = LabelPaperOutput(
        existing_labels=[
            ExistingLabelAssignment(
                name="Graph Neural Networks", confidence=0.85, rationale="GNNs are used."
            )
        ],
        new_labels=[
            ProposedNewLabel(
                name="Graph Transformers",
                description="Transformers applied to graphs.",
                rationale="No candidate covers attention on graphs.",
            )
        ],
    )
    label_dedup = LabelDedupOutput(same=False, rationale="Different granularity.")
    review_update = ReviewUpdateOutput(
        content_md="# Topics\n\nSee [@toy2024graphs] and [@toy2020nets].\n",
        change_summary="First build of the page.",
    )
    review_notes = ReviewNotesOutput(
        notes_md="## Notes\n- graphs citing [@toy2024graphs]\n", themes=["graphs"]
    )
    review_rebuild = ReviewRebuildOutput(
        content_md="# Topics\n\nFull rebuild citing [@toy2024graphs].\n",
        change_summary="Rebuilt from one cluster.",
    )

    responders: dict[LlmTask, BaseModel | LlmResponder] = {
        LlmTask.CLASSIFY_TYPE: classify_type_responder,
        LlmTask.SUMMARIZE: summarize_responder,
        LlmTask.CLASSIFY_CITATIONS: citations_responder,
        LlmTask.EXTRACT_ARTIFACTS: artifacts_responder,
        LlmTask.LABEL_PAPER: label_paper,
        LlmTask.LABEL_DEDUP: label_dedup,
        LlmTask.REVIEW_UPDATE: review_update,
        LlmTask.REVIEW_NOTES: review_notes,
        LlmTask.REVIEW_REBUILD: review_rebuild,
    }
    return FakeLlmClient(responders=responders)


def _eval_paper(title: str, key: str, cited_title: str | None = None) -> EvalPaper:
    return EvalPaper(
        title=title,
        abstract=f"Abstract of {title}.",
        paper_id=uuid4(),
        citation_key=key,
        sections=[
            EvalSection(ordinal=0, heading="Introduction", kind="intro", text="Intro [1]."),
            EvalSection(ordinal=1, heading="Methods", kind="methods", text="Methods [2]."),
        ],
        edges=[
            EvalEdge(
                edge_id=f"edge-{key}",
                reference=f"Ref of {cited_title or 'someone'}",
                cited_title=cited_title,
                contexts=[{"sentence": "We use it.", "section_kind": "methods", "page": 1}],
            )
        ],
    )


async def test_run_eval_labels_reviews_section(tmp_path: Path) -> None:
    llm = _fake_llm()
    papers = [
        _eval_paper("Toy Graph Paper", "toy2024graphs", cited_title="Toy Net Paper"),
        _eval_paper("Toy Net Paper", "toy2020nets"),
    ]
    report = await run_eval(
        llm,
        papers,
        templates=ALL_DEFAULT_TEMPLATES_BY_TASK,
        taxonomy=DEFAULT_TAXONOMY,
        label="t31",
        out_dir=tmp_path,
        labels_reviews=True,
    )
    text = report.read_text(encoding="utf-8")
    assert "## Labels and reviews" in text
    assert "fake vocabulary guidance:" in text
    assert "### label_paper — `toy2024graphs`" in text
    assert "existing `Graph Neural Networks` (confidence 0.85)" in text
    assert "NEW `Graph Transformers`" in text
    assert "### label_dedup — `Graph Transformers` vs `Graph Neural Networks`" in text
    assert "same: **False**" in text
    assert "### review_update (first build: empty current page)" in text
    assert "### review_notes (one cluster)" in text
    assert "### review_rebuild (composed from the cluster notes)" in text
    assert "See [@toy2024graphs] and [@toy2020nets]." in text  # the page content in the report

    tasks = [call.task for call in llm.calls]
    assert tasks.count(LlmTask.LABEL_PAPER) == 2  # one per eval paper
    assert tasks.count(LlmTask.LABEL_DEDUP) == 1
    assert tasks.count(LlmTask.REVIEW_UPDATE) == 1
    assert tasks.count(LlmTask.REVIEW_NOTES) == 1
    assert tasks.count(LlmTask.REVIEW_REBUILD) == 1
    for call in llm.calls:
        if call.task in (
            LlmTask.LABEL_PAPER,
            LlmTask.LABEL_DEDUP,
            LlmTask.REVIEW_UPDATE,
            LlmTask.REVIEW_NOTES,
            LlmTask.REVIEW_REBUILD,
        ):
            assert call.prompt_version == (
                f"{call.task.value}@v2"
                if call.task is LlmTask.LABEL_PAPER
                else f"{call.task.value}@v1"
            )

    # the review prompts cite exactly the eval papers' keys — no invented ones
    for task in (LlmTask.REVIEW_UPDATE, LlmTask.REVIEW_NOTES, LlmTask.REVIEW_REBUILD):
        call = next(c for c in llm.calls if c.task is task)
        rendered = {k for m in call.messages for k in CITATION_RE.findall(m["content"])}
        assert rendered == {"toy2024graphs", "toy2020nets"}
        assert "NEVER invent a citation key" in " ".join(call.messages[0]["content"].split())
    # the typed citation edge among the eval papers was rendered (toy2024graphs cites toy2020nets)
    update_call = next(c for c in llm.calls if c.task is LlmTask.REVIEW_UPDATE)
    assert "[@toy2024graphs] -> [@toy2020nets]: uses_method" in update_call.messages[-1]["content"]


async def test_run_eval_without_labels_reviews_keeps_the_old_shape(tmp_path: Path) -> None:
    llm = _fake_llm()
    report = await run_eval(
        llm,
        [_eval_paper("Toy Graph Paper", "toy2024graphs")],
        templates=ALL_DEFAULT_TEMPLATES_BY_TASK,
        taxonomy=DEFAULT_TAXONOMY,
        label="t31-off",
        out_dir=tmp_path,
    )
    text = report.read_text(encoding="utf-8")
    assert "Labels and reviews" not in text
    tasks = [call.task for call in llm.calls]
    assert not (
        {
            LlmTask.LABEL_PAPER,
            LlmTask.LABEL_DEDUP,
            LlmTask.REVIEW_UPDATE,
            LlmTask.REVIEW_NOTES,
            LlmTask.REVIEW_REBUILD,
        }
        & set(tasks)
    )
