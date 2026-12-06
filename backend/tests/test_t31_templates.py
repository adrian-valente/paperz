"""Tests for the sprint-3 default prompt templates and typed render inputs (T31).

Covers: the five label/review template rows (tasks, version 1, unique, non-empty text); every
template renders with StrictUndefined from its typed input through the render helpers (and fails
loudly when a variable is missing); the label_paper rules (prefer existing, max_labels,
abstract-basis flag); the label_dedup example-title cap; the input validation (citation keys must
cover every paper/edge key); and the citation-key discipline of the review prompts — a rendered
review prompt contains exactly the provided citation keys and instructs the model not to invent
others (design §6.8).
"""

import re
from collections.abc import Callable
from typing import Any

import pytest
from jinja2 import UndefinedError

from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import InMemoryPromptRepo
from paperz.contracts.llm import LlmMessage, PromptTemplate
from paperz.llm.defaults import (
    ALL_DEFAULT_TEMPLATES,
    ALL_DEFAULT_TEMPLATES_BY_TASK,
    DEFAULT_PROMPT_TEMPLATES,
    DEFAULT_TEMPLATES_BY_TASK,
    LABEL_REVIEW_TEMPLATES,
    LABEL_TEMPLATES,
    REVIEW_TEMPLATES,
    ClusterNotes,
    DedupLabelView,
    LabelCandidate,
    LabelDedupInput,
    LabelledPaperView,
    LabelPaperInput,
    LabelPoolView,
    ReviewEdgeView,
    ReviewNotesInput,
    ReviewPaperView,
    ReviewRebuildInput,
    ReviewUpdateInput,
    load_and_render_label_dedup,
    load_and_render_label_paper,
    load_and_render_review_notes,
    load_and_render_review_rebuild,
    load_and_render_review_update,
    render_label_dedup,
    render_label_paper,
    render_review_notes,
    render_review_rebuild,
    render_review_update,
)
from paperz.llm.prompts import render_prompt

NEW_TASKS = [
    LlmTask.LABEL_PAPER,
    LlmTask.LABEL_DEDUP,
    LlmTask.REVIEW_UPDATE,
    LlmTask.REVIEW_NOTES,
    LlmTask.REVIEW_REBUILD,
]

CITATION_RE = re.compile(r"\[@([^\]]+)\]")


def _label_paper_input(*, abstract_basis: bool = False) -> LabelPaperInput:
    return LabelPaperInput(
        pool=LabelPoolView(
            name="Topics",
            description="The main research topics of the library.",
            guidance="Prefer broad, reusable labels; no label for a single paper.",
        ),
        paper=LabelledPaperView(
            title="Attention Is All You Need",
            abstract="We propose the Transformer, a model based on attention.",
            year=2017,
            type="method",
            tldr="A sequence model based only on attention.",
            contributions=("The Transformer architecture", "State-of-the-art translation results"),
        ),
        candidates=(
            LabelCandidate(
                name="Graph Neural Networks",
                description="Papers about GNNs.",
                aliases=("GNNs",),
            ),
            LabelCandidate(name="Transformers", description="Papers about attention models."),
        ),
        max_labels=3,
        abstract_basis=abstract_basis,
    )


def _label_dedup_input() -> LabelDedupInput:
    return LabelDedupInput(
        label_a=DedupLabelView(
            name="Graph Transformers",
            description="Transformers applied to graphs.",
            example_titles=("Graphormer", "GraphiT", "Difformer", "Extra title"),
        ),
        label_b=DedupLabelView(
            name="Graph Neural Networks",
            description="GNNs: architectures, training, theory.",
            example_titles=("GCN",),
        ),
    )


def _review_papers() -> tuple[ReviewPaperView, ...]:
    return (
        ReviewPaperView(
            citation_key="vaswani2017attention",
            title="Attention Is All You Need",
            year=2017,
            type="method",
            tldr="The Transformer.",
            contributions=("Attention-only architecture",),
            abstract="We propose the Transformer.",
        ),
        ReviewPaperView(
            citation_key="brown2020language",
            title="Language Models are Few-Shot Learners",
            year=2020,
            type="method",
            tldr="GPT-3.",
            contributions=("Few-shot prompting",),
            abstract="We show few-shot prompting.",
        ),
        ReviewPaperView(
            citation_key="park2023bench",
            title="A Benchmark for LLMs",
            year=2023,
            type="observation",
            tldr="",
            contributions=(),
            abstract="We benchmark LLMs on 42 tasks.",
            abstract_basis=True,
        ),
    )


def _review_edges() -> tuple[ReviewEdgeView, ...]:
    return (
        ReviewEdgeView(
            citing_key="park2023bench",
            cited_key="brown2020language",
            types=("compares_against",),
        ),
        ReviewEdgeView(
            citing_key="brown2020language",
            cited_key="vaswani2017attention",
            types=("builds_on", "supports"),
        ),
    )


REVIEW_KEYS = ("vaswani2017attention", "brown2020language", "park2023bench")


def _review_update_input() -> ReviewUpdateInput:
    return ReviewUpdateInput(
        label_name="Transformers",
        label_description="Attention-based sequence models.",
        current_content_md="# Transformers\n\nThe field started with [@vaswani2017attention].\n",
        new_papers=_review_papers()[1:],
        edges=_review_edges(),
        citation_keys=REVIEW_KEYS,
    )


def _review_notes_input() -> ReviewNotesInput:
    return ReviewNotesInput(
        label_name="Transformers",
        label_description="Attention-based sequence models.",
        papers=_review_papers(),
        edges=_review_edges(),
        citation_keys=REVIEW_KEYS,
    )


def _review_rebuild_input() -> ReviewRebuildInput:
    return ReviewRebuildInput(
        label_name="Transformers",
        label_description="Attention-based sequence models.",
        cluster_notes=(
            ClusterNotes(
                heading="Attention models",
                notes_md="Notes citing [@vaswani2017attention] and [@brown2020language].",
                themes=("attention", "scale"),
            ),
        ),
        current_content_md="# Transformers\n\nHuman note: keep this sentence.\n",
        citation_keys=REVIEW_KEYS,
    )


# --- the shipped rows -------------------------------------------------------------------------


def test_label_review_templates_cover_exactly_the_five_new_tasks() -> None:
    assert [t.task for t in LABEL_REVIEW_TEMPLATES] == NEW_TASKS
    assert [t.task for t in LABEL_TEMPLATES] == [LlmTask.LABEL_PAPER, LlmTask.LABEL_DEDUP]
    assert [t.task for t in REVIEW_TEMPLATES] == [
        LlmTask.REVIEW_UPDATE,
        LlmTask.REVIEW_NOTES,
        LlmTask.REVIEW_REBUILD,
    ]
    for template in LABEL_REVIEW_TEMPLATES:
        assert template.version == 1
        assert len(template.system) > 100 and len(template.user) > 100
    assert len({t.task for t in LABEL_REVIEW_TEMPLATES}) == 5
    # the 0008 seed is untouched; the combined view has all eleven chat tasks (R6 adds
    # check_references via 0018)
    assert len(DEFAULT_PROMPT_TEMPLATES) == 5
    assert len(ALL_DEFAULT_TEMPLATES) == 11
    assert set(ALL_DEFAULT_TEMPLATES_BY_TASK) == (
        set(DEFAULT_TEMPLATES_BY_TASK) | set(NEW_TASKS) | {LlmTask.CHECK_REFERENCES}  # R6
    )


# --- label_paper ------------------------------------------------------------------------------


def test_label_paper_renders_from_typed_input() -> None:
    inp = _label_paper_input()
    messages = render_label_paper(ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.LABEL_PAPER], inp)
    assert [m["role"] for m in messages] == ["system", "user"]
    system, user = messages[0]["content"], messages[1]["content"]
    assert "### Topics" in system
    assert "Prefer broad, reusable labels" in system  # pool guidance rendered
    assert "at most 3 labels" in system  # max_labels rendered
    assert "### Graph Neural Networks" in system and "Aliases: GNNs" in system
    assert "Attention Is All You Need" in user
    assert "tldr: A sequence model based only on attention." in user
    assert "- The Transformer architecture" in user
    assert "Year: 2017" in user and "Paper type: method" in user
    # prefer-existing / new-label rules are in the system prompt
    assert "Prefer existing labels" in system
    assert "ONLY when no candidate fits" in system
    assert "Zero labels is a valid answer" in system


def test_label_paper_abstract_basis_renders_title_and_abstract_only() -> None:
    inp = _label_paper_input(abstract_basis=True)
    inp = LabelPaperInput(
        pool=inp.pool,
        paper=LabelledPaperView(title=inp.paper.title, abstract=inp.paper.abstract),
        candidates=inp.candidates,
        max_labels=inp.max_labels,
        abstract_basis=True,
    )
    messages = render_label_paper(ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.LABEL_PAPER], inp)
    user = messages[1]["content"]
    assert "TITLE and ABSTRACT only" in user
    assert "Attention Is All You Need" in user
    assert "tldr" not in user and "Contributions" not in user
    assert "We propose the Transformer" in user


def test_label_paper_empty_pool_renders_the_no_candidates_branch() -> None:
    inp = LabelPaperInput(
        pool=LabelPoolView(name="Empty", description="d"),
        paper=LabelledPaperView(title="T", abstract="A"),
        candidates=(),
        max_labels=5,
    )
    messages = render_label_paper(ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.LABEL_PAPER], inp)
    assert "no labels in this pool yet" in messages[0]["content"]


def test_label_paper_input_validates() -> None:
    with pytest.raises(ValueError):
        LabelPaperInput(
            pool=LabelPoolView(name="P", description="d"),
            paper=LabelledPaperView(title="T", abstract="A"),
            candidates=(),
            max_labels=0,
        )
    with pytest.raises(ValueError):
        LabelPaperInput(
            pool=LabelPoolView(name="P", description="d"),
            paper=LabelledPaperView(title="T", abstract="A"),
            candidates=(LabelCandidate(name=" ", description="d"),),
            max_labels=1,
        )


# --- label_dedup ------------------------------------------------------------------------------


def test_label_dedup_renders_and_caps_example_titles_at_three() -> None:
    inp = _label_dedup_input()
    variables = inp.variables()
    assert variables["label_a"]["example_titles"] == ["Graphormer", "GraphiT", "Difformer"]
    assert variables["label_b"]["example_titles"] == ["GCN"]
    messages = render_label_dedup(ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.LABEL_DEDUP], inp)
    system, user = messages[0]["content"], messages[1]["content"]
    assert "### Graph Transformers" in user and "### Graph Neural Networks" in user
    assert "- Graphormer" in user and "- Extra title" not in user
    assert "same = true" in system and "same = false" in system
    with pytest.raises(ValueError):
        LabelDedupInput(
            label_a=DedupLabelView(name=" ", description="d"),
            label_b=DedupLabelView(name="B", description="d"),
        )


# --- review prompts: rendering and citation-key discipline -------------------------------------


@pytest.mark.parametrize(
    "task,inp,render",
    [
        (LlmTask.REVIEW_UPDATE, _review_update_input(), render_review_update),
        (LlmTask.REVIEW_NOTES, _review_notes_input(), render_review_notes),
        (LlmTask.REVIEW_REBUILD, _review_rebuild_input(), render_review_rebuild),
    ],
)
def test_review_prompts_render_from_typed_inputs(
    task: LlmTask,
    inp: Any,
    render: Callable[[PromptTemplate, Any], list[LlmMessage]],
) -> None:
    template = ALL_DEFAULT_TEMPLATES_BY_TASK[task]
    messages = render(template, inp)
    assert [m["role"] for m in messages] == ["system", "user"]
    system, user = messages[0]["content"], messages[1]["content"]
    flat_system = " ".join(system.split())
    assert "### Transformers" in system or "Label: Transformers" in user
    assert "NEVER invent a citation key" in flat_system
    if task in (LlmTask.REVIEW_UPDATE, LlmTask.REVIEW_REBUILD):
        # the default page structure of design §6.8 is stated where the page is composed
        assert "Overview" in system and "Timeline" in system
    # every provided citation key is listed as allowed
    for key in REVIEW_KEYS:
        assert key in system + user


@pytest.mark.parametrize(
    "task,inp,render",
    [
        (LlmTask.REVIEW_UPDATE, _review_update_input(), render_review_update),
        (LlmTask.REVIEW_NOTES, _review_notes_input(), render_review_notes),
        (LlmTask.REVIEW_REBUILD, _review_rebuild_input(), render_review_rebuild),
    ],
)
def test_rendered_review_prompts_contain_exactly_the_provided_citation_keys(
    task: LlmTask,
    inp: Any,
    render: Callable[[PromptTemplate, Any], list[LlmMessage]],
) -> None:
    """Design §6.8: only keys of papers in the library may be cited, unknown keys are stripped.
    The rendered prompt's citations must be exactly the provided ``citation_keys`` — no more, no
    less — and the prompt must instruct the model not to invent others."""
    template = ALL_DEFAULT_TEMPLATES_BY_TASK[task]
    messages = render(template, inp)
    rendered_keys = {key for m in messages for key in CITATION_RE.findall(m["content"])}
    assert rendered_keys == set(REVIEW_KEYS)
    assert "NEVER invent a citation key" in " ".join(messages[0]["content"].split())


def test_review_update_renders_current_page_new_papers_and_edges() -> None:
    messages = render_review_update(
        ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.REVIEW_UPDATE], _review_update_input()
    )
    user = messages[1]["content"]
    assert "The field started with [@vaswani2017attention]." in user  # existing page preserved
    assert "### [@brown2020language] Language Models are Few-Shot Learners (2020) — method" in user
    assert "Labelled from the abstract only" in user  # abstract-basis paper flagged
    assert "Abstract: We benchmark LLMs on 42 tasks." in user
    assert "[@park2023bench] -> [@brown2020language]: compares_against" in user
    assert "[@brown2020language] -> [@vaswani2017attention]: builds_on, supports" in user
    # integrate / preserve rules
    flat_system = " ".join(messages[0]["content"].split())
    assert "PRESERVE existing content" in flat_system
    assert "integrate the new papers into the EXISTING structure" in flat_system


def test_review_rebuild_renders_cluster_notes_and_current_page() -> None:
    messages = render_review_rebuild(
        ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.REVIEW_REBUILD], _review_rebuild_input()
    )
    user = messages[1]["content"]
    assert "## Attention models" in user
    assert "Themes: attention; scale" in user
    assert "Human note: keep this sentence." in user  # current page for continuity
    assert "HUMAN-WRITTEN text" in " ".join(messages[0]["content"].split())


def test_review_inputs_reject_keys_outside_citation_keys() -> None:
    papers = _review_papers()
    with pytest.raises(ValueError, match="citation key"):
        ReviewUpdateInput(
            label_name="L",
            label_description="d",
            current_content_md="",
            new_papers=(papers[0],),
            citation_keys=("other2020x",),  # does not cover vaswani2017attention
        )
    with pytest.raises(ValueError, match="edge key"):
        ReviewNotesInput(
            label_name="L",
            label_description="d",
            papers=(papers[0],),
            edges=(ReviewEdgeView(citing_key="a", cited_key="b"),),
            citation_keys=("vaswani2017attention",),
        )
    with pytest.raises(ValueError, match="citation_keys"):
        ReviewRebuildInput(
            label_name="L",
            label_description="d",
            cluster_notes=(ClusterNotes(heading="h", notes_md="n"),),
            citation_keys=(),
        )


# --- StrictUndefined ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "template,variables",
    [
        (
            ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.LABEL_PAPER],
            _label_paper_input().variables(),
        ),
        (
            ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.LABEL_DEDUP],
            _label_dedup_input().variables(),
        ),
        (
            ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.REVIEW_UPDATE],
            _review_update_input().variables(),
        ),
        (
            ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.REVIEW_NOTES],
            _review_notes_input().variables(),
        ),
        (
            ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.REVIEW_REBUILD],
            _review_rebuild_input().variables(),
        ),
    ],
)
def test_templates_render_strictly_a_missing_variable_is_a_loud_error(
    template: PromptTemplate, variables: dict[str, Any]
) -> None:
    # the full input renders
    assert render_prompt(template, **variables)
    # dropping any variable the template uses raises, never renders empty
    for key in variables:
        with pytest.raises(UndefinedError):
            render_prompt(template, **{k: v for k, v in variables.items() if k != key})


# --- the load_and_render helpers (PromptRepo path used by T32/T34) ------------------------------


async def test_load_and_render_helpers_use_the_active_repo_row() -> None:
    repo = InMemoryPromptRepo(list(ALL_DEFAULT_TEMPLATES))
    messages, version = await load_and_render_label_paper(repo, _label_paper_input())
    assert version == "label_paper@v1"
    assert "### Topics" in messages[0]["content"]
    messages, version = await load_and_render_label_dedup(repo, _label_dedup_input())
    assert version == "label_dedup@v1"
    assert "### Graph Transformers" in messages[1]["content"]
    messages, version = await load_and_render_review_update(repo, _review_update_input())
    assert version == "review_update@v1"
    messages, version = await load_and_render_review_notes(repo, _review_notes_input())
    assert version == "review_notes@v1"
    messages, version = await load_and_render_review_rebuild(repo, _review_rebuild_input())
    assert version == "review_rebuild@v1"
    # taxonomy versions (e.g. the pool version) join the composite prompt_version
    _, version = await load_and_render_label_paper(
        repo, _label_paper_input(), taxonomy_versions={"label_pools": 3}
    )
    assert version == "label_paper@v1|label_pools@v3"
