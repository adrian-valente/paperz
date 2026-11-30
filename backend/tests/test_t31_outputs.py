"""Tests for the output models of the sprint-3 label/review LLM tasks (T31).

Each model validates good payloads and rejects bad ones (missing/extra keys, empty rationale,
confidence out of range, wrong types), the JSON schemas are strict-mode friendly (closed objects,
all properties required, no unconstrained schema), and
:func:`paperz.schemas.llm_outputs.output_model_for` dispatches the five new tasks.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from paperz.contracts.domain import LlmTask
from paperz.schemas.llm_outputs import output_model_for
from paperz.schemas.llm_outputs_labels import (
    ExistingLabelAssignment,
    LabelDedupOutput,
    LabelPaperOutput,
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)

GOOD_LABEL_PAPER: dict[str, Any] = {
    "existing_labels": [
        {
            "name": "Graph Neural Networks",  # a candidate name (or alias) — resolved by the caller
            "confidence": 0.9,
            "rationale": "The abstract says 'we propose a GNN for molecule property prediction'.",
        }
    ],
    "new_labels": [
        {
            "name": "Graph Transformers",
            "description": "Transformer architectures applied to graph-structured data.",
            "rationale": "No candidate covers attention on graphs; this paper introduces one.",
        }
    ],
}


def test_label_paper_output_validates_good_and_rejects_bad() -> None:
    output = LabelPaperOutput.model_validate(GOOD_LABEL_PAPER)
    assert output.existing_labels[0] == ExistingLabelAssignment(
        name="Graph Neural Networks",
        confidence=0.9,
        rationale="The abstract says 'we propose a GNN for molecule property prediction'.",
    )
    assert output.new_labels[0].name == "Graph Transformers"

    # zero labels is a valid answer (empty lists, keys still present)
    empty = LabelPaperOutput.model_validate({"existing_labels": [], "new_labels": []})
    assert empty.existing_labels == [] and empty.new_labels == []

    bad = [
        {
            **GOOD_LABEL_PAPER,
            "existing_labels": [{**GOOD_LABEL_PAPER["existing_labels"][0], "name": ""}],
        },
        {
            **GOOD_LABEL_PAPER,
            "existing_labels": [{**GOOD_LABEL_PAPER["existing_labels"][0], "confidence": 1.5}],
        },
        {
            **GOOD_LABEL_PAPER,
            "existing_labels": [{**GOOD_LABEL_PAPER["existing_labels"][0], "confidence": -0.1}],
        },
        {
            **GOOD_LABEL_PAPER,
            "existing_labels": [
                {
                    k: v
                    for k, v in GOOD_LABEL_PAPER["existing_labels"][0].items()
                    if k != "rationale"
                }
            ],
        },
        {
            **GOOD_LABEL_PAPER,
            "new_labels": [{**GOOD_LABEL_PAPER["new_labels"][0], "description": ""}],
        },
        {**GOOD_LABEL_PAPER, "extra": 1},  # extra="forbid"
        {k: v for k, v in GOOD_LABEL_PAPER.items() if k != "new_labels"},  # missing required
        {
            **GOOD_LABEL_PAPER,
            "new_labels": [{**GOOD_LABEL_PAPER["new_labels"][0], "confidence": 0.5}],
        },  # no such field
    ]
    for payload in bad:
        with pytest.raises(ValidationError):
            LabelPaperOutput.model_validate(payload)


GOOD_DEDUP: dict[str, Any] = {
    "same": True,
    "rationale": "Both labels cover graph neural networks; 'GNN' is just an abbreviation.",
}


def test_label_dedup_output_validates_good_and_rejects_bad() -> None:
    assert LabelDedupOutput.model_validate(GOOD_DEDUP).same is True
    assert LabelDedupOutput.model_validate({**GOOD_DEDUP, "same": False}).same is False
    for payload in [
        {k: v for k, v in GOOD_DEDUP.items() if k != "same"},
        {**GOOD_DEDUP, "same": "maybe"},  # not a bool
        {**GOOD_DEDUP, "rationale": ""},
        {**GOOD_DEDUP, "extra": 1},
    ]:
        with pytest.raises(ValidationError):
            LabelDedupOutput.model_validate(payload)


GOOD_REVIEW_PAGE: dict[str, Any] = {
    "content_md": "# Transformers\n\nSee [@vaswani2017attention].\n",
    "change_summary": "Added the 2023 benchmark paper under Key results.",
}


def test_review_page_outputs_validate_good_and_reject_bad() -> None:
    for model in (ReviewUpdateOutput, ReviewRebuildOutput):
        output = model.model_validate(GOOD_REVIEW_PAGE)
        assert "[@vaswani2017attention]" in output.content_md
        assert output.change_summary
        for payload in [
            {k: v for k, v in GOOD_REVIEW_PAGE.items() if k != "content_md"},
            {**GOOD_REVIEW_PAGE, "content_md": ""},
            {**GOOD_REVIEW_PAGE, "change_summary": ""},
            {**GOOD_REVIEW_PAGE, "extra": 1},
        ]:
            with pytest.raises(ValidationError):
                model.model_validate(payload)


GOOD_NOTES: dict[str, Any] = {
    "notes_md": "## Themes\n- attention scales well\n",
    "themes": ["attention", "scale"],
}


def test_review_notes_output_validates_good_and_rejects_bad() -> None:
    output = ReviewNotesOutput.model_validate(GOOD_NOTES)
    assert output.themes == ["attention", "scale"]
    assert ReviewNotesOutput.model_validate({**GOOD_NOTES, "themes": []}).themes == []
    for payload in [
        {k: v for k, v in GOOD_NOTES.items() if k != "notes_md"},
        {**GOOD_NOTES, "notes_md": ""},
        {**GOOD_NOTES, "themes": "attention"},  # not a list
        {**GOOD_NOTES, "extra": 1},
    ]:
        with pytest.raises(ValidationError):
            ReviewNotesOutput.model_validate(payload)


def _assert_strict_friendly(schema: dict[str, Any], path: str = "$") -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "object" or "properties" in schema:
            assert schema.get("additionalProperties") is False, path
            properties = schema.get("properties", {})
            required = schema.get("required", [])
            assert set(required) == set(properties), (path, required)
            for name, prop in properties.items():
                assert prop, f"{path}.{name} is an empty schema"
                _assert_strict_friendly(prop, f"{path}.{name}")
        for key, value in schema.items():
            if key not in ("properties",):
                _assert_strict_friendly(value, f"{path}.{key}")
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            _assert_strict_friendly(value, f"{path}[{index}]")


def test_output_json_schemas_are_strict_mode_friendly() -> None:
    for model in (
        LabelPaperOutput,
        LabelDedupOutput,
        ReviewUpdateOutput,
        ReviewNotesOutput,
        ReviewRebuildOutput,
    ):
        _assert_strict_friendly(model.model_json_schema())


def test_output_model_for_dispatches_the_new_tasks() -> None:
    assert output_model_for(LlmTask.LABEL_PAPER) is LabelPaperOutput
    assert output_model_for(LlmTask.LABEL_DEDUP) is LabelDedupOutput
    assert output_model_for(LlmTask.REVIEW_UPDATE) is ReviewUpdateOutput
    assert output_model_for(LlmTask.REVIEW_NOTES) is ReviewNotesOutput
    assert output_model_for(LlmTask.REVIEW_REBUILD) is ReviewRebuildOutput
    with pytest.raises(ValueError):
        output_model_for(LlmTask.EMBED)  # returns vectors, no output model
