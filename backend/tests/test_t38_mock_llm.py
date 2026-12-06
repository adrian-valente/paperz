"""Tests for the T38 sprint-3 mock LLM answerers (:mod:`paperz.devtools.mock_llm`).

Each answerer is exercised through :func:`complete_from_request` with a request body built the
way :mod:`paperz.llm.client` builds it: the **real default prompt template rendered with the
typed input** (so the parsing the mock does is the parsing of the shipped prompts), the output
model's JSON schema as ``response_format``, and the model class name as ``json_schema.name``.
The answers must validate against the Pydantic output models and behave as documented:

- ``label_paper`` proposes new Title-Case labels from the title's content words on an empty
  pool, prefers existing candidates (matched through names *and* aliases) that share a word
  with the title/tldr, respects the prompt's ``max_labels`` cap, and reports confidence in
  [0.5, 0.95];
- ``label_dedup`` answers ``same`` exactly when the two names share their first word;
- ``review_update`` / ``review_rebuild`` write the default Markdown sections citing only the
  allowed ``[@key]``s parsed from the prompt, plus one invented key (:data:`INVENTED_CITATION_KEY`)
  that the engine strips;
- ``review_notes`` answers short notes plus themes.

No network, no real provider: the mock answers in-process.
"""

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from paperz.devtools.mock_llm import (
    INVENTED_CITATION_KEY,
    SCHEMA_ANSWERERS,
    complete_from_request,
)
from paperz.devtools.mock_sources import create_app
from paperz.llm.defaults.labels import (
    LABEL_DEDUP_TEMPLATE,
    LABEL_PAPER_TEMPLATE,
    DedupLabelView,
    LabelCandidate,
    LabelDedupInput,
    LabelledPaperView,
    LabelPaperInput,
    LabelPoolView,
    render_label_dedup,
    render_label_paper,
)
from paperz.llm.defaults.reviews import (
    REVIEW_NOTES_TEMPLATE,
    REVIEW_REBUILD_TEMPLATE,
    REVIEW_UPDATE_TEMPLATE,
    ClusterNotes,
    ReviewNotesInput,
    ReviewPaperView,
    ReviewRebuildInput,
    ReviewUpdateInput,
    render_review_notes,
    render_review_rebuild,
    render_review_update,
)
from paperz.schemas.llm_outputs_labels import (
    LabelDedupOutput,
    LabelPaperOutput,
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)

CITATION_RE = re.compile(r"\[@([^\[\]]+)\]")

SEED_TITLE = "Synthetic federated study of hierarchical and contrastive (c25d3224)"
SEED_ABSTRACT = "This synthetic abstract describes federated hierarchical contrastive learning."


def _chat_body(messages: Sequence[Mapping[str, Any]], model_cls: type[Any]) -> dict[str, Any]:
    """A request body shaped like the LLM client's (response format = the model's schema)."""
    return {
        "model": "mistral/mistral-large-4",
        "messages": list(messages),
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": model_cls.__name__,
                "schema": model_cls.model_json_schema(),
                "strict": True,
            },
        },
    }


def _complete(body: dict[str, Any]) -> dict[str, Any]:
    response = complete_from_request(body)
    content: dict[str, Any] = json.loads(response["choices"][0]["message"]["content"])
    return content


def _label_paper_body(
    inp: LabelPaperInput,
    *,
    model_cls: type[Any] = LabelPaperOutput,
) -> dict[str, Any]:
    return _chat_body(render_label_paper(LABEL_PAPER_TEMPLATE, inp), model_cls)


def _pool() -> LabelPoolView:
    return LabelPoolView(
        name="Topics",
        description="Main topics of the library.",
        guidance="Short, reusable names; prefer existing labels.",
    )


def _paper(title: str = SEED_TITLE) -> LabelledPaperView:
    return LabelledPaperView(
        title=title,
        abstract=SEED_ABSTRACT,
        year=2024,
        type="method",
        tldr="A mock tldr about federated contrastive learning.",
        contributions=("Federated training at scale",),
    )


# --- label_paper ---------------------------------------------------------------------------


def test_label_paper_proposes_new_labels_from_title_words_on_an_empty_pool() -> None:
    body = _label_paper_body(
        LabelPaperInput(pool=_pool(), paper=_paper(), candidates=(), max_labels=5)
    )
    content = _complete(body)
    output = LabelPaperOutput.model_validate(content)
    assert output.existing_labels == []
    assert [label.name for label in output.new_labels] == ["Federated", "Federated Hierarchical"]
    for label in output.new_labels:
        assert label.name[0].isupper(), "Title Case"
        assert label.description and label.rationale
    # Deterministic per request.
    assert _complete(body) == content


def test_label_paper_prefers_candidates_sharing_a_word_with_title_or_tldr() -> None:
    candidates = (
        LabelCandidate(
            name="Federated Learning", description="Federated stuff.", aliases=("Federated",)
        ),
        LabelCandidate(name="Quantum Computing", description="Quantum stuff."),
    )
    body = _label_paper_body(
        LabelPaperInput(pool=_pool(), paper=_paper(), candidates=candidates, max_labels=5)
    )
    output = LabelPaperOutput.model_validate(_complete(body))
    # "Federated" is an alias of "Federated Learning": the canonical name is returned.
    assert [label.name for label in output.existing_labels] == ["Federated Learning"]
    assert output.new_labels == []
    for label in output.existing_labels:
        assert 0.5 <= label.confidence <= 0.95
        assert label.rationale


def test_label_paper_matches_on_tldr_words_when_the_title_shares_nothing() -> None:
    paper = _paper(title="A completely unrelated headline (ab12cd34)")
    # tldr mentions "contrastive"; the candidate is "Contrastive Learning".
    candidates = (LabelCandidate(name="Contrastive Learning", description="Contrastive stuff."),)
    body = _label_paper_body(
        LabelPaperInput(pool=_pool(), paper=paper, candidates=candidates, max_labels=5)
    )
    output = LabelPaperOutput.model_validate(_complete(body))
    assert [label.name for label in output.existing_labels] == ["Contrastive Learning"]
    assert output.new_labels == []


def test_label_paper_respects_the_max_labels_cap() -> None:
    # Two candidates share words with the title, but max_labels = 1.
    candidates = (
        LabelCandidate(name="Federated", description="x"),
        LabelCandidate(name="Contrastive", description="y"),
    )
    body = _label_paper_body(
        LabelPaperInput(pool=_pool(), paper=_paper(), candidates=candidates, max_labels=1)
    )
    output = LabelPaperOutput.model_validate(_complete(body))
    assert len(output.existing_labels) + len(output.new_labels) == 1

    # Empty pool with max_labels = 1: exactly one new label is proposed.
    body = _label_paper_body(
        LabelPaperInput(pool=_pool(), paper=_paper(), candidates=(), max_labels=1)
    )
    output = LabelPaperOutput.model_validate(_complete(body))
    assert len(output.new_labels) == 1
    assert output.existing_labels == []


def test_label_paper_never_duplicates_candidate_names_or_aliases() -> None:
    # The title's first content words are covered by a candidate's aliases: the candidate
    # matches as existing, and no proposed new label duplicates any candidate name or alias.
    candidates = (
        LabelCandidate(
            name="Other", description="x", aliases=("Federated", "Federated Hierarchical")
        ),
    )
    body = _label_paper_body(
        LabelPaperInput(pool=_pool(), paper=_paper(), candidates=candidates, max_labels=5)
    )
    output = LabelPaperOutput.model_validate(_complete(body))
    names = [label.name for label in output.existing_labels] + [
        label.name for label in output.new_labels
    ]
    assert len(names) == len({name.lower() for name in names})


# --- label_dedup ---------------------------------------------------------------------------


def _dedup_body(name_a: str, name_b: str) -> dict[str, Any]:
    inp = LabelDedupInput(
        label_a=DedupLabelView(name=name_a, description="desc a", example_titles=("T1",)),
        label_b=DedupLabelView(name=name_b, description="desc b", example_titles=("T2",)),
    )
    return _chat_body(render_label_dedup(LABEL_DEDUP_TEMPLATE, inp), LabelDedupOutput)


def test_label_dedup_same_only_when_the_first_words_match() -> None:
    same_body = _dedup_body("Attention Mechanisms", "Attention Models")
    output = LabelDedupOutput.model_validate(_complete(same_body))
    assert output.same is True
    assert output.rationale

    different_body = _dedup_body("Attention Mechanisms", "Diffusion Models")
    output = LabelDedupOutput.model_validate(_complete(different_body))
    assert output.same is False

    # Deterministic per request.
    assert _complete(same_body) == _complete(same_body)


# --- review pages ----------------------------------------------------------------------------


def _review_papers() -> tuple[ReviewPaperView, ...]:
    return (
        ReviewPaperView(
            citation_key="smith2021graph",
            title="Graph nets",
            year=2021,
            type="method",
            tldr="Graph nets tldr.",
            contributions=("c1",),
        ),
        ReviewPaperView(
            citation_key="jones2020diffusion",
            title="Diffusion models",
            year=2020,
            type="method",
            tldr="Diffusion tldr.",
        ),
    )


REVIEW_SECTIONS = (
    "Overview",
    "Main threads",
    "Methods landscape",
    "Datasets & resources",
    "Key results & points of disagreement",
    "Open questions",
    "Timeline",
)


def _cited_keys(content_md: str) -> set[str]:
    keys: set[str] = set()
    for group in CITATION_RE.findall(content_md):
        keys.update(k.strip().lstrip("@").split(",")[0] for k in group.split(";") if k.strip())
    return keys


def test_review_update_cites_only_allowed_keys_plus_the_invented_one() -> None:
    inp = ReviewUpdateInput(
        label_name="Federated",
        label_description="Federated learning papers.",
        current_content_md="",
        new_papers=_review_papers(),
        citation_keys=("smith2021graph", "jones2020diffusion", "lee2019old"),
    )
    body = _chat_body(render_review_update(REVIEW_UPDATE_TEMPLATE, inp), ReviewUpdateOutput)
    content = _complete(body)
    output = ReviewUpdateOutput.model_validate(content)
    for section in REVIEW_SECTIONS:
        assert f"## {section}" in output.content_md, section
    keys = _cited_keys(output.content_md)
    assert keys <= {"smith2021graph", "jones2020diffusion", "lee2019old", INVENTED_CITATION_KEY}
    # The new papers are cited, and the invented key is present in the raw answer (the engine
    # strips it — that path is covered by the review tests and asserted absent in E2E).
    assert {"smith2021graph", "jones2020diffusion"} <= keys
    assert INVENTED_CITATION_KEY in keys
    assert len(output.change_summary) > 10
    assert _complete(body) == content


def test_review_rebuild_cites_only_allowed_keys_plus_the_invented_one() -> None:
    inp = ReviewRebuildInput(
        label_name="Federated",
        label_description="Federated learning papers.",
        cluster_notes=(
            ClusterNotes(
                heading="Cluster 1", notes_md="notes citing [@smith2021graph]", themes=("t1",)
            ),
        ),
        current_content_md="# Old page\n",
        citation_keys=("smith2021graph", "jones2020diffusion"),
    )
    body = _chat_body(render_review_rebuild(REVIEW_REBUILD_TEMPLATE, inp), ReviewRebuildOutput)
    output = ReviewRebuildOutput.model_validate(_complete(body))
    for section in REVIEW_SECTIONS:
        assert f"## {section}" in output.content_md, section
    keys = _cited_keys(output.content_md)
    assert keys <= {"smith2021graph", "jones2020diffusion", INVENTED_CITATION_KEY}
    # The allowed-keys list of review_rebuild is in the USER message: real keys must be cited.
    assert keys & {"smith2021graph", "jones2020diffusion"}, keys
    assert INVENTED_CITATION_KEY in keys
    assert output.change_summary


def test_review_notes_answers_short_notes_and_themes() -> None:
    inp = ReviewNotesInput(
        label_name="Federated Learning",
        label_description="Federated learning papers.",
        papers=_review_papers(),
        citation_keys=("smith2021graph", "jones2020diffusion"),
    )
    body = _chat_body(render_review_notes(REVIEW_NOTES_TEMPLATE, inp), ReviewNotesOutput)
    output = ReviewNotesOutput.model_validate(_complete(body))
    assert output.themes, "themes must be a non-empty list of short phrases"
    assert all(isinstance(theme, str) and theme for theme in output.themes)
    assert output.notes_md
    keys = _cited_keys(output.notes_md)
    assert keys <= {"smith2021graph", "jones2020diffusion"}
    # The cluster's papers (the "### [@key]" headings of the user message) are cited.
    assert keys & {"smith2021graph", "jones2020diffusion"}, keys
    assert _complete(body) == _complete(body)


# --- dispatch and HTTP route -----------------------------------------------------------------


def test_all_sprint3_models_have_answerers() -> None:
    assert set(SCHEMA_ANSWERERS) == {
        "LabelPaperOutput",
        "LabelDedupOutput",
        "ReviewUpdateOutput",
        "ReviewNotesOutput",
        "ReviewRebuildOutput",
        "CheckReferencesOutput",  # R6 (0018)
    }


async def test_sprint3_answer_served_over_http() -> None:
    app = create_app(synthetic=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://mock.test"
    ) as client:
        body = _label_paper_body(
            LabelPaperInput(pool=_pool(), paper=_paper(), candidates=(), max_labels=3)
        )
        response = await client.post("/llm/v1/chat/completions", json=body)
        assert response.status_code == 200
        content = json.loads(response.json()["choices"][0]["message"]["content"])
        output = LabelPaperOutput.model_validate(content)
        assert output.new_labels
