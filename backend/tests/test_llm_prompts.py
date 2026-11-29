"""Tests for the default prompt templates (T17): rendering with StrictUndefined, content guards.

Every shipped template must render for realistic variables (the variables each task documents in
``paperz.llm.defaults.templates``), must fail loudly when a variable is missing (StrictUndefined),
and must carry the taxonomy and the echo/"not reported" rules the prompts promise.
"""

import json

import pytest
from jinja2 import UndefinedError

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import PromptTemplate
from paperz.llm.defaults import (
    DEFAULT_CITATION_TYPES,
    DEFAULT_PAPER_TYPES,
    DEFAULT_PROMPT_TEMPLATES,
    DEFAULT_TEMPLATES_BY_TASK,
    merged_summary_schema,
)
from paperz.llm.prompts import prompt_version, render_prompt


def _paper_type_vars() -> list[dict[str, str]]:
    return [
        {"key": t.key, "name": t.name, "description": t.description} for t in DEFAULT_PAPER_TYPES
    ]


def _citation_type_vars() -> list[dict[str, str]]:
    return [
        {"key": t.key, "name": t.name, "description": t.description, "prompt_hint": t.prompt_hint}
        for t in DEFAULT_CITATION_TYPES
    ]


def _realistic_variables(task: LlmTask) -> dict[str, object]:
    """Realistic variables for each task, as documented in ``llm/defaults/templates.py``."""
    merged = merged_summary_schema(
        next(t for t in DEFAULT_PAPER_TYPES if t.key == "method"),
        [next(t for t in DEFAULT_PAPER_TYPES if t.key == "observation")],
    )
    if task is LlmTask.CLASSIFY_TYPE:
        return {
            "paper_types": _paper_type_vars(),
            "title": "Attention Is All You Need",
            "abstract": "We propose a new simple network architecture, the Transformer...",
            "intro": "Recurrent neural networks ... (truncated intro)",
            "conclusion": "We propose the Transformer ... (truncated conclusion)",
            "headings": ["Introduction", "Background", "Model Architecture", "Experiments"],
        }
    if task is LlmTask.SUMMARIZE:
        return {
            "title": "Attention Is All You Need",
            "abstract": "We propose the Transformer...",
            "primary_type": {
                "key": "method",
                "name": "Method / tool / algorithm",
                "description": next(
                    t for t in DEFAULT_PAPER_TYPES if t.key == "method"
                ).description,
            },
            "summary_instructions": "Fill every field from the paper's text...",
            "summary_schema_json": json.dumps(merged, indent=2, ensure_ascii=False),
            "secondary_fields": [
                {
                    "name": "data_availability",
                    "description": "Where the data is",
                    "from_type": "observation",
                }
            ],
            "full_text": "Full text of the paper ...",
            "section_notes": [],
        }
    if task is LlmTask.SUMMARIZE_SECTION_NOTES:
        return {
            "title": "Attention Is All You Need",
            "abstract": "We propose the Transformer...",
            "max_notes_per_section": 6,
            "sections": [
                {
                    "ordinal": 0,
                    "heading": "Introduction",
                    "kind": "intro",
                    "text": "RNNs are slow...",
                },
                {
                    "ordinal": 1,
                    "heading": "Model Architecture",
                    "kind": "methods",
                    "text": "The encoder...",
                },
            ],
        }
    if task is LlmTask.CLASSIFY_CITATIONS:
        return {
            "paper_b": {"title": "BERT", "abstract": "We introduce BERT...", "type": "method"},
            "citation_types": _citation_type_vars(),
            "edges": [
                {
                    "edge_id": "edge-1",
                    "reference": "Vaswani et al., 2017",
                    "cited_title": "Attention Is All You Need",
                    "cited_abstract": "The Transformer...",
                    "s2_intent": "methodology",
                    "contexts": [
                        {
                            "sentence": "We use the Transformer [1] as our encoder.",
                            "section_kind": "methods",
                            "page": 3,
                        },
                        {
                            "sentence": "Our model follows [1].",
                            "section_kind": "methods",
                            "page": None,
                        },
                    ],
                },
                {
                    "edge_id": "edge-2",
                    "reference": "Joulin et al., 2017",
                    "cited_title": "Bag of Tricks...",
                    "cited_abstract": None,
                    "s2_intent": None,
                    "contexts": [],
                },
            ],
        }
    if task is LlmTask.EXTRACT_ARTIFACTS:
        return {
            "title": "Some paper",
            "availability_sections": [
                {
                    "heading": "Data availability",
                    "kind": "data_availability",
                    "text": "Data at https://doi.org/10.5281/zenodo.123.",
                },
                {
                    "heading": "Code availability",
                    "kind": "code_availability",
                    "text": "Code at https://github.com/org/repo.",
                },
            ],
            "regex_hits": [
                {"reference": "https://github.com/org/repo", "match_type": "url"},
                {"reference": "GSE123456", "match_type": "accession"},
                {"reference": "10.5281/zenodo.123", "match_type": "dataset_doi"},
            ],
        }
    raise AssertionError(f"no variables defined for {task}")


def test_shipped_templates_cover_every_chat_task_at_version_1() -> None:
    assert {t.task for t in DEFAULT_PROMPT_TEMPLATES} == {
        LlmTask.CLASSIFY_TYPE,
        LlmTask.SUMMARIZE,
        LlmTask.SUMMARIZE_SECTION_NOTES,
        LlmTask.CLASSIFY_CITATIONS,
        LlmTask.EXTRACT_ARTIFACTS,
    }
    assert LlmTask.EMBED not in DEFAULT_TEMPLATES_BY_TASK  # embed returns vectors, no prompt
    for template in DEFAULT_PROMPT_TEMPLATES:
        assert template.version == 1
        assert template.system.strip()
        assert template.user.strip()
        assert isinstance(template, PromptTemplate)


@pytest.mark.parametrize("task", sorted(DEFAULT_TEMPLATES_BY_TASK, key=str))
def test_every_default_template_renders_with_realistic_variables(task: LlmTask) -> None:
    messages = render_prompt(DEFAULT_TEMPLATES_BY_TASK[task], **_realistic_variables(task))
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[0]["content"].strip()
    assert messages[1]["content"].strip()


@pytest.mark.parametrize("task", sorted(DEFAULT_TEMPLATES_BY_TASK, key=str))
def test_missing_variable_raises_strict_undefined(task: LlmTask) -> None:
    variables = _realistic_variables(task)
    variables.pop(next(iter(variables)))
    with pytest.raises(UndefinedError):
        render_prompt(DEFAULT_TEMPLATES_BY_TASK[task], **variables)


def test_render_prompt_omits_blank_system() -> None:
    template = PromptTemplate(task=LlmTask.SUMMARIZE, version=1, system="  ", user="hi {{ title }}")
    messages = render_prompt(template, title="T")
    assert messages == [{"role": "user", "content": "hi T"}]


def test_classify_type_prompt_renders_whole_taxonomy_and_evidence_rule() -> None:
    variables = _realistic_variables(LlmTask.CLASSIFY_TYPE)
    messages = render_prompt(DEFAULT_TEMPLATES_BY_TASK[LlmTask.CLASSIFY_TYPE], **variables)
    system, user = messages[0]["content"], messages[1]["content"]
    for paper_type in DEFAULT_PAPER_TYPES:
        assert f"### {paper_type.key}" in system
        assert paper_type.description in system
    # borderline decision rules the sprint plan calls out
    assert "method" in system and "observation" in system
    assert "review" in system and "framework" in system
    assert "benchmark" in system
    assert "rationale" in system and "ONE sentence" in system
    assert "Attention Is All You Need" in user
    assert "Introduction" in user and "Model Architecture" in user


def test_summarize_prompt_renders_schema_secondary_fields_and_both_input_modes() -> None:
    base = _realistic_variables(LlmTask.SUMMARIZE)
    messages = render_prompt(DEFAULT_TEMPLATES_BY_TASK[LlmTask.SUMMARIZE], **base)
    user = messages[1]["content"]
    assert "MethodSummary" in user
    assert '"data_availability"' in user  # secondary field merged into the schema
    assert "from observation" in user
    assert "Full text of the paper" in user
    assert "null when the paper does not report it" in " ".join(user.split())

    map_reduce = dict(
        base, full_text="", section_notes=[{"heading": "Intro", "notes": ["n1", "n2"]}]
    )
    user_reduce = render_prompt(DEFAULT_TEMPLATES_BY_TASK[LlmTask.SUMMARIZE], **map_reduce)[1][
        "content"
    ]
    assert "Per-section notes" in user_reduce
    assert "## Intro" in user_reduce and "- n1" in user_reduce and "- n2" in user_reduce
    assert "Full text of the paper" not in user_reduce


def test_summarize_section_notes_prompt_renders_sections_and_echo_rule() -> None:
    messages = render_prompt(
        DEFAULT_TEMPLATES_BY_TASK[LlmTask.SUMMARIZE_SECTION_NOTES],
        **_realistic_variables(LlmTask.SUMMARIZE_SECTION_NOTES),
    )
    system, user = messages[0]["content"], messages[1]["content"]
    assert "echo its ordinal and heading exactly" in system
    assert "up to\n  6 notes" in system
    assert "### [0] Introduction (intro)" in user
    assert "### [1] Model Architecture (methods)" in user


def test_classify_citations_prompt_renders_taxonomy_edges_and_fallback_rule() -> None:
    messages = render_prompt(
        DEFAULT_TEMPLATES_BY_TASK[LlmTask.CLASSIFY_CITATIONS],
        **_realistic_variables(LlmTask.CLASSIFY_CITATIONS),
    )
    system, user = messages[0]["content"], messages[1]["content"]
    for citation_type in DEFAULT_CITATION_TYPES:
        assert f"### {citation_type.key}" in system
        assert citation_type.prompt_hint in system
    assert 'types=["background"]' in system and "confidence <= 0.4" in system
    assert "echo its edge_id exactly" in system
    # both edges are rendered, contexts with section kind and page, empty contexts marked
    assert "edge_id: edge-1" in user and "edge_id: edge-2" in user
    assert "[methods, p. 3] We use the Transformer [1] as our encoder." in user
    assert "(no context sentences available)" in user
    assert "External intent hint: methodology" in user
    assert "B's type: method" in user


def test_extract_artifacts_prompt_renders_sections_hits_and_irrelevant_rule() -> None:
    messages = render_prompt(
        DEFAULT_TEMPLATES_BY_TASK[LlmTask.EXTRACT_ARTIFACTS],
        **_realistic_variables(LlmTask.EXTRACT_ARTIFACTS),
    )
    system, user = messages[0]["content"], messages[1]["content"]
    assert "NOT this paper's code" in system  # a cited tool's repository is not this paper's code
    assert "echo its reference exactly" in system
    assert "## Data availability (data_availability)" in user
    assert "- https://github.com/org/repo (url)" in user
    assert "- GSE123456 (accession)" in user
    assert "- 10.5281/zenodo.123 (dataset_doi)" in user


def test_t16_prompt_version_identifies_task_template_and_taxonomy() -> None:
    template = DEFAULT_TEMPLATES_BY_TASK[LlmTask.CLASSIFY_TYPE]
    version = prompt_version(
        LlmTask.CLASSIFY_TYPE, template, {"paper_types": 3, "citation_types": 2}
    )
    assert version == "classify_type@v1|citation_types@v2|paper_types@v3"
    assert prompt_version(LlmTask.SUMMARIZE, template) == "summarize@v1"
