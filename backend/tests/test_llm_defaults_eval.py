"""Tests for the eval harness : ``paperz.devtools.llm_eval`` run with ``FakeLlmClient`` —
never a real provider (see CONTRIBUTING.md: tests never call a real LLM). Covers fixture
parsing, the regex-hit stand-in, edge
sampling/batching, the full ``run_eval`` report (full-text and map-reduce modes), and that the real
client is only constructed lazily inside the CLI.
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
    build_real_client,
    find_regex_hits,
    parse_fixture_markdown,
    run_eval,
    sample_edges,
)
from paperz.llm.defaults import DEFAULT_TEMPLATES_BY_TASK
from paperz.schemas.llm_outputs import (
    CitationEdgeClassification,
    ExtractedArtifact,
    LlmArtifactKind,
)

FIXTURE_MD = """\
# A Toy Paper About Graphs

## Abstract

We study graph neural networks on small graphs and report accuracy numbers.

## Introduction

Graph neural networks are widely used [1]. We build on them.

## Methods

We use the dataset of Smith et al. [2] and the model of Doe [3].
Code is available at https://github.com/org/toy. Data: GSE123456, doi 10.5281/zenodo.42.

## Results

Our model outperforms Doe [3] by 3 points.

## Data availability

The data are deposited at https://doi.org/10.5281/zenodo.42 under accession GSE123456.
"""


def test_parse_fixture_markdown(tmp_path: Path) -> None:
    path = tmp_path / "toy.md"
    path.write_text(FIXTURE_MD, encoding="utf-8")
    paper = parse_fixture_markdown(path)
    assert paper.title == "A Toy Paper About Graphs"
    assert paper.abstract.startswith("We study graph neural networks")
    headings = [s.heading for s in paper.sections]
    assert "Introduction" in headings and "Data availability" in headings
    kinds = {s.heading: s.kind for s in paper.sections}
    assert kinds["Data availability"] == "data_availability"
    assert kinds["Methods"] == "methods"
    assert all(s.ordinal == i for i, s in enumerate(paper.sections))
    assert "https://github.com/org/toy" in paper.full_text


def test_find_regex_hits() -> None:
    text = (
        "Code at https://github.com/org/toy and https://gitlab.com/a/b. "
        "Data in GSE123456 and PRJNA999, doi: 10.5281/zenodo.42, also 10.1038/xyz (not a dataset). "
        "HuggingFace: https://huggingface.co/org/model. Duplicate GSE123456."
    )
    hits = find_regex_hits(text)
    references = [h["reference"] for h in hits]
    assert "https://github.com/org/toy" in references
    assert "https://gitlab.com/a/b" in references
    assert "https://huggingface.co/org/model" in references
    assert "GSE123456" in references
    assert "PRJNA999" in references
    assert "10.5281/zenodo.42" in references
    assert "10.1038/xyz" not in references  # not a dataset DOI host
    assert len(references) == len(set(references))  # deduplicated
    assert {h["match_type"] for h in hits} <= {"url", "dataset_doi", "accession"}


def test_sample_edges_is_deterministic_and_capped() -> None:
    edges = [EvalEdge(edge_id=f"e{i}", reference=f"ref {i}") for i in range(50)]
    assert sample_edges(edges, 10) == [edges[int(i * 5)] for i in range(10)]
    assert sample_edges(edges[:5], 10) == edges[:5]


def _make_fake_llm() -> FakeLlmClient:
    def classify_type_responder(
        messages: Sequence[LlmMessage], model: type[BaseModel]
    ) -> BaseModel:
        return model.model_validate(
            {
                "primary_type": "method",
                "secondary_types": ["observation"],
                "confidence": 0.88,
                "rationale": "The abstract says 'we propose' and reports new measurements.",
            }
        )

    def summarize_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        fields_model = cast(Any, model.model_fields["fields"].annotation)
        fields: dict[str, Any] = {name: None for name in fields_model.model_fields}
        first = next(iter(fields_model.model_fields))
        fields[first] = "filled from the paper"
        return model.model_validate(
            {
                "tldr": "A toy tldr of at most two sentences.",
                "contributions": ["c1", "c2"],
                "fields": fields,
            }
        )

    def notes_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        return model.model_validate(
            {
                "sections": [
                    {
                        "ordinal": int(m.group(1)),
                        "heading": m.group(2),
                        "notes": ["key point"],
                    }
                    for m in re.finditer(r"### \[(\d+)\] ([^\n(]+)", messages[-1]["content"])
                ]
            }
        )

    def citations_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        edge_ids = re.findall(r"edge_id: (\S+)", messages[-1]["content"])
        return model.model_validate(
            {
                "edges": [
                    CitationEdgeClassification(
                        edge_id=edge_id,
                        types=["uses_method"] if i % 2 == 0 else ["background"],
                        confidence=0.8 if i % 2 == 0 else 0.3,
                        rationale=f"Context for {edge_id} shows a direct use.",
                    ).model_dump()
                    for i, edge_id in enumerate(edge_ids)
                ]
            }
        )

    def artifacts_responder(messages: Sequence[LlmMessage], model: type[BaseModel]) -> BaseModel:
        references = re.findall(r"^- (\S+) \((\w+)\)$", messages[-1]["content"], re.MULTILINE)
        return model.model_validate(
            {
                "artifacts": [
                    ExtractedArtifact(
                        reference=ref,
                        kind=LlmArtifactKind.CODE if "github" in ref else LlmArtifactKind.DATASET,
                        label="toy",
                        rationale="The availability section states it.",
                    ).model_dump()
                    for ref, _ in references
                ]
            }
        )

    responders: dict[LlmTask, BaseModel | LlmResponder] = {
        LlmTask.CLASSIFY_TYPE: classify_type_responder,
        LlmTask.SUMMARIZE: summarize_responder,
        LlmTask.SUMMARIZE_SECTION_NOTES: notes_responder,
        LlmTask.CLASSIFY_CITATIONS: citations_responder,
        LlmTask.EXTRACT_ARTIFACTS: artifacts_responder,
    }
    return FakeLlmClient(responders=responders)


def _toy_paper(n_edges: int = 3) -> EvalPaper:
    return EvalPaper(
        title="A Toy Paper About Graphs",
        abstract="We study graph neural networks on small graphs.",
        paper_id=uuid4(),
        sections=[
            EvalSection(ordinal=0, heading="Introduction", kind="intro", text="GNNs are used [1]."),
            EvalSection(
                ordinal=1,
                heading="Methods",
                kind="methods",
                text="We use the dataset of Smith [2]. Code: https://github.com/org/toy",
            ),
            EvalSection(
                ordinal=2,
                heading="Data availability",
                kind="data_availability",
                text="Data at GSE123456 and 10.5281/zenodo.42.",
            ),
        ],
        edges=[
            EvalEdge(
                edge_id=f"edge-{i}",
                reference=f"Ref {i}",
                cited_title=f"Cited {i}",
                contexts=[
                    {"sentence": f"We use ref {i} here.", "section_kind": "methods", "page": 2}
                ],
            )
            for i in range(n_edges)
        ],
    )


async def test_run_eval_writes_report_and_calls_all_tasks(tmp_path: Path) -> None:
    llm = _make_fake_llm()
    report = await run_eval(
        llm,
        [_toy_paper()],
        templates=DEFAULT_TEMPLATES_BY_TASK,
        taxonomy=DEFAULT_TAXONOMY,
        label="unit",
        out_dir=tmp_path,
        max_edges=10,
    )
    assert report.exists() and report.name.endswith("-unit.md")
    text = report.read_text(encoding="utf-8")
    assert text.startswith("# LLM eval")
    assert "## A Toy Paper About Graphs" in text
    assert "### classify_type — primary `method` (confidence 0.88)" in text
    assert "secondary: ['observation']" in text
    assert "### summarize" in text and "**tldr:** A toy tldr" in text
    assert "- c1" in text
    assert "| `problem` |" in text  # summary field rendered as a table row
    assert "### classify_citations (3 sampled edges)" in text
    assert "`edge-0` → ['uses_method']" in text
    assert "`edge-1` → ['background']" in text
    assert "### extract_artifacts" in text
    assert "code: `https://github.com/org/toy`" in text
    assert "## Totals" in text and "cost: $" in text

    tasks = [call.task for call in llm.calls]
    assert LlmTask.CLASSIFY_TYPE in tasks
    assert LlmTask.SUMMARIZE in tasks
    assert LlmTask.CLASSIFY_CITATIONS in tasks
    assert LlmTask.EXTRACT_ARTIFACTS in tasks
    # prompt_version comes from T16's helper: "<task>@v1|<taxonomy>@v1|..."
    for call in llm.calls:
        assert call.prompt_version.startswith(f"{call.task.value}@v1|")
        assert "paper_types@v1" in call.prompt_version
        assert "citation_types@v1" in call.prompt_version
    assert all(call.paper_id is not None for call in llm.calls)
    # full text fits: no map step
    assert LlmTask.SUMMARIZE_SECTION_NOTES not in tasks


async def test_run_eval_map_reduce_and_edge_batching(tmp_path: Path) -> None:
    llm = _make_fake_llm()
    paper = _toy_paper(n_edges=45)
    await run_eval(
        llm,
        [paper],
        templates=DEFAULT_TEMPLATES_BY_TASK,
        taxonomy=DEFAULT_TAXONOMY,
        label="mr",
        out_dir=tmp_path,
        max_edges=25,  # -> 2 classify_citations calls (EDGES_PER_CALL = 20)
        max_full_text_chars=10,  # -> map-reduce path
    )
    tasks = [call.task for call in llm.calls]
    assert tasks.count(LlmTask.SUMMARIZE_SECTION_NOTES) == 1
    assert tasks.count(LlmTask.CLASSIFY_CITATIONS) == 2
    assert tasks.count(LlmTask.SUMMARIZE) == 1
    # the reduce call receives the section notes, not the full text
    summarize_call = next(c for c in llm.calls if c.task is LlmTask.SUMMARIZE)
    assert "Per-section notes" in summarize_call.messages[-1]["content"]
    assert "Full text of the paper" not in summarize_call.messages[-1]["content"]
    # the notes come from the map call's echoed sections
    notes_call = next(c for c in llm.calls if c.task is LlmTask.SUMMARIZE_SECTION_NOTES)
    assert "### [0] Introduction (intro)" in notes_call.messages[-1]["content"]


async def test_build_real_client_uses_t16_create_llm_client() -> None:
    """T16 is merged: build_real_client must return T16's wired client (no provider call — the
    engine is only connected on first use, so constructing and closing it is safe in tests)."""
    from paperz.core.settings import Settings
    from paperz.llm.client import LiteLlmClient

    client = build_real_client(Settings(env="test"))
    assert isinstance(client, LiteLlmClient)
    await client.aclose()
