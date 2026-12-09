"""Tests for the seventh default paper type ``experiment``, the classify_type template v2, and
the dynamic output models / prompts built from them.

Covers the task's acceptance points: the new type renders in the (v2) classify_type prompt, the
per-call ``Literal`` enum of active keys (``schemas/llm_outputs.classify_type_output_model``)
includes ``experiment``, the summary output model builds from the type's ``summary_schema``, and
the 0008 version-1 seed is decoupled from the seven shipped types (so migration 0011 owns the
``experiment`` row).
"""

from typing import Any, cast

import pytest
import sqlalchemy as sa
from jinja2 import UndefinedError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.llm.defaults import (
    CLASSIFY_TYPE_TEMPLATE_V2,
    DEFAULT_PAPER_TYPES,
    DEFAULT_PAPER_TYPES_V1,
    DEFAULT_PROMPT_TEMPLATES,
    DEFAULT_TEMPLATE_UPGRADES,
    DEFAULT_TEMPLATES_BY_TASK,
    EXPERIMENT,
    PAPER_TYPES_BY_KEY,
    default_seed_rows,
    merged_summary_schema,
)
from paperz.llm.defaults.templates import CLASSIFY_TYPE_SYSTEM, CLASSIFY_TYPE_SYSTEM_V2
from paperz.llm.prompts import prompt_version, render_prompt
from paperz.schemas.llm_outputs import (
    build_summary_fields_model,
    classify_type_output_model,
    summarize_output_model,
)

EXPERIMENT_FIELDS = {
    "hypothesis",
    "experimental_design",
    "system_or_sample",
    "measurements",
    "results",
    "verdict_on_hypothesis",
    "limitations",
    "data_availability",
}
EXPERIMENT_DESIGN_FIELDS = {"manipulation", "conditions", "controls", "randomization_blinding"}


def _classify_type_vars() -> dict[str, object]:
    return {
        "paper_types": [
            {"key": t.key, "name": t.name, "description": t.description}
            for t in DEFAULT_PAPER_TYPES
        ],
        "title": "Does Drug X Reduce Tumor Growth in Mice?",
        "abstract": "We test the hypothesis that drug X reduces tumor growth ...",
        "intro": "Cancer remains ... (truncated intro)",
        "conclusion": "Our results support the hypothesis ... (truncated conclusion)",
        "headings": ["Introduction", "Methods", "Results", "Discussion"],
    }


# --- the type itself --------------------------------------------------------------------------


def test_experiment_is_the_seventh_default_type() -> None:
    assert len(DEFAULT_PAPER_TYPES) == 7
    assert {t.key for t in DEFAULT_PAPER_TYPES} == {
        "observation",
        "experiment",
        "method",
        "theory",
        "proof",
        "review",
        "opinion",
    }
    assert PAPER_TYPES_BY_KEY["experiment"] is EXPERIMENT
    assert EXPERIMENT.version == 1
    assert EXPERIMENT.name.strip()
    assert EXPERIMENT.summary_instructions.strip()
    # the decision rules versus observation and method are in the description
    assert "observation" in EXPERIMENT.description
    assert "method" in EXPERIMENT.description
    assert "hypothesis" in EXPERIMENT.description
    assert "controls" in EXPERIMENT.description


def test_0008_seed_stays_at_six_types_so_0011_owns_the_experiment_row() -> None:
    assert len(DEFAULT_PAPER_TYPES_V1) == 6
    assert "experiment" not in {t.key for t in DEFAULT_PAPER_TYPES_V1}
    rows = default_seed_rows()
    assert len(rows.paper_types) == 6
    assert "experiment" not in {r["key"] for r in rows.paper_types}
    # the shipped templates are still the five version-1 rows of 0008
    assert len(DEFAULT_PROMPT_TEMPLATES) == 5
    assert all(t.version == 1 for t in DEFAULT_PROMPT_TEMPLATES)
    assert DEFAULT_TEMPLATES_BY_TASK[LlmTask.CLASSIFY_TYPE].system == CLASSIFY_TYPE_SYSTEM
    # the v2 template ships next to them, for migration 0011
    assert DEFAULT_TEMPLATE_UPGRADES == (CLASSIFY_TYPE_TEMPLATE_V2,)
    assert CLASSIFY_TYPE_TEMPLATE_V2.version == 2
    assert CLASSIFY_TYPE_TEMPLATE_V2.system == CLASSIFY_TYPE_SYSTEM_V2
    assert CLASSIFY_TYPE_SYSTEM_V2 != CLASSIFY_TYPE_SYSTEM


def test_experiment_summary_schema_is_well_formed() -> None:
    schema = EXPERIMENT.summary_schema
    assert schema["title"] == "ExperimentSummary"
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == EXPERIMENT_FIELDS
    assert set(schema["required"]) == set(schema["properties"])
    for name, prop in schema["properties"].items():
        assert prop.get("description", "").strip(), f"experiment.{name} has no description"
        types = prop["type"] if isinstance(prop["type"], list) else [prop["type"]]
        assert "null" in types, f"experiment.{name} must be nullable"
    design = schema["properties"]["experimental_design"]
    assert "object" in design["type"] and "null" in design["type"]
    assert design["additionalProperties"] is False
    assert set(design["properties"]) == EXPERIMENT_DESIGN_FIELDS
    assert set(design["required"]) == set(design["properties"])
    for name, prop in design["properties"].items():
        assert prop.get("description", "").strip(), f"experiment.experimental_design.{name}"
        types = prop["type"] if isinstance(prop["type"], list) else [prop["type"]]
        assert "null" in types, f"experiment.experimental_design.{name} must be nullable"
    assert "array" in schema["properties"]["measurements"]["type"]
    assert schema["properties"]["measurements"]["items"] == {"type": "string"}


def test_experiment_secondary_fields_are_a_subset() -> None:
    properties = EXPERIMENT.summary_schema["properties"]
    assert EXPERIMENT.secondary_fields
    assert set(EXPERIMENT.secondary_fields) <= set(properties)


def test_merged_summary_schema_adds_experiment_secondary_fields() -> None:
    method = PAPER_TYPES_BY_KEY["method"]
    merged = merged_summary_schema(method, [EXPERIMENT])
    for field_name in ("hypothesis", "verdict_on_hypothesis", "data_availability"):
        assert field_name in merged["properties"]
        assert "[secondary type: experiment]" in merged["properties"][field_name]["description"]
    # the primary type wins on conflicts (method already has limitations/results)
    assert "[secondary type" not in merged["properties"]["limitations"]["description"]
    assert set(merged["required"]) == set(merged["properties"])


# --- dynamic output models --------------------------------------------------------------------


def test_classify_type_enum_includes_experiment() -> None:
    keys = [t.key for t in DEFAULT_PAPER_TYPES]
    model = classify_type_output_model(keys)
    schema = model.model_json_schema()
    enum = schema["properties"]["primary_type"]["enum"]
    assert "experiment" in enum
    assert set(enum) == set(keys)

    good = {
        "primary_type": "experiment",
        "secondary_types": ["observation"],
        "confidence": 0.8,
        "rationale": "The abstract states 'we test whether X reduces Y' and compares treated vs "
        "control mice.",
    }
    output = model.model_validate(good)
    assert output.primary_type == "experiment"  # type: ignore[attr-defined]

    with pytest.raises(ValidationError):
        model.model_validate({**good, "primary_type": "unknown_type"})
    with pytest.raises(ValidationError):
        model.model_validate({**good, "secondary_types": ["experiment", "nope"]})


def test_summary_output_model_builds_from_the_experiment_schema() -> None:
    model = cast(Any, summarize_output_model(EXPERIMENT.summary_schema))
    fields_model = build_summary_fields_model(EXPERIMENT.summary_schema)
    assert set(fields_model.model_fields) == EXPERIMENT_FIELDS

    good: dict[str, Any] = {
        "tldr": "We tested whether drug X shrinks tumors in mice and found it does.",
        "contributions": ["First controlled test of drug X in this model"],
        "fields": {
            "hypothesis": "Drug X reduces tumor growth by at least 30% vs vehicle.",
            "experimental_design": {
                "manipulation": "Daily intraperitoneal injection of drug X (10 mg/kg)",
                "conditions": ["drug X 10 mg/kg (n=12)", "vehicle (n=12)"],
                "controls": "Vehicle-only arm, same schedule",
                "randomization_blinding": "Randomized; outcome measured blinded",
            },
            "system_or_sample": "40 female BALB/c mice with subcutaneous 4T1 tumors",
            "measurements": ["Tumor volume by caliper every 2 days", "Final tumor weight"],
            "results": "Tumor volume 42% lower at day 14 (p<0.001); weight 0.31g vs 0.55g.",
            "verdict_on_hypothesis": (
                "Supported: 42% reduction exceeds the predicted 30% (p<0.001)."
            ),
            "limitations": "Single tumor model; short follow-up.",
            "data_availability": "Raw data at GEO GSE999999.",
        },
    }
    output = model.model_validate(good)
    assert output.fields.verdict_on_hypothesis.startswith("Supported")
    assert output.fields.experimental_design.conditions == [
        "drug X 10 mg/kg (n=12)",
        "vehicle (n=12)",
    ]

    # nulls are fine ("not reported")
    nulls = {**good, "fields": {**good["fields"], "experimental_design": None, "limitations": None}}
    assert model.model_validate(nulls).fields.experimental_design is None
    # a missing field is rejected (all properties required)
    with pytest.raises(ValidationError):
        model.model_validate(
            {**good, "fields": {k: v for k, v in good["fields"].items() if k != "hypothesis"}}
        )
    # an unknown field is rejected (extra="forbid")
    with pytest.raises(ValidationError):
        model.model_validate({**good, "fields": {**good["fields"], "invented": "x"}})
    # a wrong type is rejected
    with pytest.raises(ValidationError):
        model.model_validate({**good, "fields": {**good["fields"], "measurements": "tumor volume"}})
    # a nested object missing a subfield is rejected
    with pytest.raises(ValidationError):
        model.model_validate(
            {
                **good,
                "fields": {
                    **good["fields"],
                    "experimental_design": {"manipulation": "x", "conditions": []},
                },
            }
        )


# --- the v2 classify_type prompt ---------------------------------------------------------------


def test_classify_type_v2_template_renders_experiment_and_the_decision_rule() -> None:
    messages = render_prompt(CLASSIFY_TYPE_TEMPLATE_V2, **_classify_type_vars())
    assert [m["role"] for m in messages] == ["system", "user"]
    system, user = messages[0]["content"], messages[1]["content"]
    # the whole taxonomy renders, including the new type with its description
    for paper_type in DEFAULT_PAPER_TYPES:
        assert f"### {paper_type.key}" in system
        assert paper_type.description in system
    assert "### experiment" in system
    assert EXPERIMENT.description in system
    # the experiment vs observation decision rule, and the method rule, are in the v2 system text
    assert "Experiment vs observation" in system
    assert "hypothesis-agnostic" in system
    assert "NOT an\n    `experiment`" in system
    assert "new protocol" in system
    # ... and absent from the v1 text (which 0008 seeded and 0011 compares against)
    assert "Experiment vs observation" not in CLASSIFY_TYPE_SYSTEM
    # the user message is unchanged and renders the paper excerpt
    assert "Does Drug X Reduce Tumor Growth in Mice?" in user
    assert "Section headings: Introduction; Methods; Results; Discussion" in user


def test_classify_type_v2_template_is_strict_undefined() -> None:
    variables = _classify_type_vars()
    variables.pop("abstract")
    with pytest.raises(UndefinedError):
        render_prompt(CLASSIFY_TYPE_TEMPLATE_V2, **variables)


def test_prompt_version_distinguishes_v1_and_v2() -> None:
    taxonomy_versions = {f"paper_types:{t.key}": t.version for t in DEFAULT_PAPER_TYPES}
    v1 = prompt_version(
        LlmTask.CLASSIFY_TYPE, DEFAULT_TEMPLATES_BY_TASK[LlmTask.CLASSIFY_TYPE], taxonomy_versions
    )
    v2 = prompt_version(LlmTask.CLASSIFY_TYPE, CLASSIFY_TYPE_TEMPLATE_V2, taxonomy_versions)
    assert v1.startswith("classify_type@v1|")
    assert v2.startswith("classify_type@v2|")
    assert "paper_types:experiment@v1" in v2
    assert v1 != v2  # adding the type/template version makes existing classify_type outputs stale


# --- on the migrated test database (db) --------------------------------------------------------


@pytest.mark.db
async def test_migrated_db_has_experiment_active_and_classify_type_v2_active(
    db_session: AsyncSession,
) -> None:
    """``make test`` migrates to head (0011): the active taxonomy has the seven types including
    ``experiment``, and the active classify_type template is the shipped v2."""
    keys = (
        await db_session.execute(
            sa.text("SELECT key, version FROM paper_types WHERE active ORDER BY key")
        )
    ).all()
    assert [k for k, _ in keys] == sorted(t.key for t in DEFAULT_PAPER_TYPES)
    assert all(v == 1 for _, v in keys)

    active = (
        await db_session.execute(
            sa.text(
                'SELECT version, system, "user" FROM prompt_templates '
                "WHERE task = 'classify_type' AND active"
            )
        )
    ).one()
    assert active[0] == 2
    assert active[1] == CLASSIFY_TYPE_SYSTEM_V2

    # the per-call enum built from the live active keys includes experiment
    model = classify_type_output_model([k for k, _ in keys])
    enum = model.model_json_schema()["properties"]["primary_type"]["enum"]
    assert "experiment" in enum
