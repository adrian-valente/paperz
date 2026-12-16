"""Tests for the default taxonomies, seed rows and LLM output models (extended by ).

Covers: the default paper types and 7 citation types of design §6.5 (schema shape, field
descriptions, secondary fields) - the original six plus ``experiment`` type -
``merged_summary_schema``, the seed rows / ``ensure_defaults`` (idempotent, never re-activates a
deactivated row), migration ``0008_T17_seed_defaults`` (up/down/up on a throwaway database, with
and without tables; at head, 0011 adds the ``experiment`` type and the classify_type v2
template), and the output models in ``paperz.schemas.llm_outputs`` (good answers validate, bad ones
are rejected, JSON schemas are strict-mode friendly).
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import LlmTask
from paperz.core.settings import Settings
from paperz.llm.defaults import (
    DEFAULT_CITATION_TYPES,
    DEFAULT_PAPER_TYPES,
    PAPER_TYPES_BY_KEY,
    default_seed_rows,
    ensure_defaults,
    merged_summary_schema,
)
from paperz.llm.defaults.chat import CHAT_TEMPLATE
from paperz.llm.defaults.seed import (
    LLM_TASK_ENUM,
    citation_types_table,
    paper_types_table,
    prompt_templates_table,
)
from paperz.models.enums import PG_ENUMS
from paperz.schemas.llm_outputs import (
    ClassifyCitationsOutput,
    ClassifyTypeOutput,
    ExtractArtifactsOutput,
    LlmArtifactKind,
    SectionNotes,
    SummarizeSectionNotesOutput,
    build_summary_fields_model,
    output_model_for,
    summarize_output_model,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]

#: The chat tasks whose prompt templates 0008 seeds (its version-1 rows; they stay these five
#: forever - later tasks are seeded by their own migrations).
SEED_0008_CHAT_TASKS = [
    LlmTask.CLASSIFY_TYPE.value,
    LlmTask.SUMMARIZE.value,
    LlmTask.SUMMARIZE_SECTION_NOTES.value,
    LlmTask.CLASSIFY_CITATIONS.value,
    LlmTask.EXTRACT_ARTIFACTS.value,
]

#: The chat tasks whose prompt templates are seeded at head: 0008's five plus the five
#: label/review tasks of 0013 (T31, sprint 3). 0008's own seed rows stay the five of
#: ``SEED_0008_CHAT_TASKS`` forever.
SEEDED_CHAT_TASKS = [
    *SEED_0008_CHAT_TASKS,
    LlmTask.LABEL_PAPER.value,
    LlmTask.LABEL_DEDUP.value,
    LlmTask.REVIEW_UPDATE.value,
    LlmTask.REVIEW_NOTES.value,
    LlmTask.REVIEW_REBUILD.value,
    LlmTask.CHECK_REFERENCES.value,  # R6 (0018)
    LlmTask.CHAT.value,  # C3 (0026, sprint 7)
]

DESIGN_PAPER_TYPE_KEYS = {
    "observation",
    "experiment",
    "method",
    "theory",
    "proof",
    "review",
    "opinion",
}
DESIGN_PAPER_TYPE_FIELDS = {
    "observation": {
        "system_or_sample",
        "what_was_measured",
        "data_collection",
        "key_findings",
        "novelty",
        "data_availability",
        "caveats",
    },
    "experiment": {
        "hypothesis",
        "experimental_design",
        "system_or_sample",
        "measurements",
        "results",
        "verdict_on_hypothesis",
        "limitations",
        "data_availability",
    },
    "method": {
        "problem",
        "prior_limitations",
        "key_idea",
        "approach",
        "evaluation",
        "results",
        "limitations",
        "code_availability",
    },
    "theory": {
        "phenomena_addressed",
        "assumptions",
        "core_constructs",
        "predictions",
        "relation_to_prior_frameworks",
        "empirical_support",
    },
    "proof": {
        "statement",
        "assumptions",
        "proof_technique",
        "significance",
        "generalizes_or_improves",
    },
    "review": {
        "scope",
        "organization",
        "consensus_points",
        "controversies",
        "open_questions",
        "key_references",
    },
    "opinion": {
        "thesis",
        "arguments",
        "evidence_cited",
        "counterarguments_addressed",
        "recommendations",
    },
}
DESIGN_CITATION_TYPE_KEYS = {
    "uses_data",
    "uses_method",
    "builds_on",
    "compares_against",
    "supports",
    "contradicts",
    "background",
}


# --- default paper types ---------------------------------------------------------------------


def test_default_paper_types_match_design_6_5_table() -> None:
    assert {t.key for t in DEFAULT_PAPER_TYPES} == DESIGN_PAPER_TYPE_KEYS
    for paper_type in DEFAULT_PAPER_TYPES:
        assert paper_type.name.strip()
        assert paper_type.description.strip()
        assert paper_type.summary_instructions.strip()
        assert paper_type.version == 1
        fields = DESIGN_PAPER_TYPE_FIELDS[paper_type.key]
        assert set(paper_type.summary_schema["properties"]) == fields, paper_type.key


def test_paper_type_summary_schemas_are_well_formed() -> None:
    for paper_type in DEFAULT_PAPER_TYPES:
        schema = paper_type.summary_schema
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        for name, prop in schema["properties"].items():
            assert prop.get("description", "").strip(), (
                f"{paper_type.key}.{name} has no description"
            )
            # every field is nullable so the model can answer null ("not reported")
            types = prop["type"] if isinstance(prop["type"], list) else [prop["type"]]
            assert "null" in types, f"{paper_type.key}.{name} must be nullable"
            if "array" in types:
                assert prop["items"] == {"type": "string"}
            if "object" in types:
                assert prop["additionalProperties"] is False
                assert set(prop["required"]) == set(prop["properties"])


def test_paper_type_descriptions_carry_borderline_rules() -> None:
    method = PAPER_TYPES_BY_KEY["method"]
    assert "dataset" in method.description  # method paper with a new dataset
    review = PAPER_TYPES_BY_KEY["review"]
    assert "framework" in review.description  # review that proposes a framework
    observation = PAPER_TYPES_BY_KEY["observation"]
    assert "benchmark" in observation.description  # benchmark paper


def test_secondary_fields_are_a_subset_of_the_schema() -> None:
    for paper_type in DEFAULT_PAPER_TYPES:
        properties = paper_type.summary_schema["properties"]
        assert set(paper_type.secondary_fields) <= set(properties), paper_type.key
        assert paper_type.secondary_fields  # non-empty: the design's method+observation example


def test_merged_summary_schema_adds_secondary_fields() -> None:
    method = PAPER_TYPES_BY_KEY["method"]
    observation = PAPER_TYPES_BY_KEY["observation"]
    merged = merged_summary_schema(method, [observation])
    # design §6.5b example: a method paper that is also an observation gets data_availability
    assert "data_availability" in merged["properties"]
    assert set(merged["properties"]) == set(method.summary_schema["properties"]) | set(
        observation.secondary_fields
    )
    description = merged["properties"]["data_availability"]["description"]
    assert "[secondary type: observation]" in description
    assert merged["additionalProperties"] is False
    assert set(merged["required"]) == set(merged["properties"])


def test_merged_summary_schema_primary_wins_on_conflict() -> None:
    merged = merged_summary_schema(PAPER_TYPES_BY_KEY["review"], [PAPER_TYPES_BY_KEY["review"]])
    assert "scope" in merged["properties"]
    assert "[secondary type" not in merged["properties"]["scope"]["description"]


# --- default citation types ------------------------------------------------------------------


def test_default_citation_types_match_design_6_5() -> None:
    assert {t.key for t in DEFAULT_CITATION_TYPES} == DESIGN_CITATION_TYPE_KEYS
    for citation_type in DEFAULT_CITATION_TYPES:
        assert citation_type.name.strip()
        assert citation_type.description.strip()
        assert citation_type.prompt_hint.strip()
        assert citation_type.version == 1


# --- seed rows -------------------------------------------------------------------------------


def test_seed_rows_are_version_1_active_and_unique() -> None:
    rows = default_seed_rows()
    assert len(rows.paper_types) == 6
    assert len(rows.citation_types) == 7
    assert len(rows.prompt_templates) == 5
    for table_rows, key_name in (
        (rows.paper_types, "key"),
        (rows.citation_types, "key"),
        (rows.prompt_templates, "task"),
    ):
        keys = [str(row[key_name]) for row in table_rows]
        assert len(keys) == len(set(keys))
        for row in table_rows:
            assert row["version"] == 1
            assert row["active"] is True
    # one template per chat task of 0008's seed (embed has none)
    assert {str(row["task"]) for row in rows.prompt_templates} == set(SEED_0008_CHAT_TASKS)
    # binding column names only (server defaults fill id/timestamps)
    assert set(rows.paper_types[0]) == {
        "key",
        "name",
        "description",
        "summary_schema",
        "summary_instructions",
        "secondary_fields",
        "active",
        "version",
    }
    assert set(rows.citation_types[0]) == {
        "key",
        "name",
        "description",
        "prompt_hint",
        "active",
        "version",
    }
    assert set(rows.prompt_templates[0]) == {"task", "version", "system", "user", "active"}


# --- output models ---------------------------------------------------------------------------


GOOD_CLASSIFY_TYPE: dict[str, Any] = {
    "primary_type": "method",
    "secondary_types": ["observation"],
    "confidence": 0.9,
    "rationale": "The abstract states 'we propose a new model' and evaluates it on a benchmark.",
}


def test_classify_type_output_validates_good_and_rejects_bad() -> None:
    output = ClassifyTypeOutput.model_validate(GOOD_CLASSIFY_TYPE)
    assert output.primary_type == "method"
    assert output.secondary_types == ["observation"]

    bad = [
        {**GOOD_CLASSIFY_TYPE, "primary_type": ""},  # empty key
        {**GOOD_CLASSIFY_TYPE, "confidence": 1.5},  # out of range
        {**GOOD_CLASSIFY_TYPE, "confidence": -0.1},
        {**GOOD_CLASSIFY_TYPE, "rationale": ""},  # empty rationale
        {**GOOD_CLASSIFY_TYPE, "extra": 1},  # extra="forbid"
        {k: v for k, v in GOOD_CLASSIFY_TYPE.items() if k != "confidence"},  # missing required
        {**GOOD_CLASSIFY_TYPE, "confidence": "high"},  # wrong type
    ]
    for payload in bad:
        with pytest.raises(ValidationError):
            ClassifyTypeOutput.model_validate(payload)


def test_section_notes_output_validates_and_echoes() -> None:
    output = SummarizeSectionNotesOutput.model_validate(
        {"sections": [{"ordinal": 2, "heading": "Methods", "notes": ["n1", "n2"]}]}
    )
    assert output.sections[0] == SectionNotes(ordinal=2, heading="Methods", notes=["n1", "n2"])
    with pytest.raises(ValidationError):
        SummarizeSectionNotesOutput.model_validate(
            {"sections": [{"ordinal": 0, "heading": "H", "notes": []}]}
        )
    with pytest.raises(ValidationError):
        SummarizeSectionNotesOutput.model_validate({"sections": []})


GOOD_CITATIONS: dict[str, Any] = {
    "edges": [
        {
            "edge_id": "edge-1",
            "types": ["uses_method", "compares_against"],
            "confidence": 0.85,
            "rationale": (
                "'We use the Transformer [1]' shows direct use; Table 2 compares against it."
            ),
        },
        {
            "edge_id": "edge-2",
            "types": ["background"],
            "confidence": 0.3,
            "rationale": "No context sentences.",
        },
    ]
}


def test_classify_citations_output_validates_multi_label_and_echo() -> None:
    output = ClassifyCitationsOutput.model_validate(GOOD_CITATIONS)
    assert output.edges[0].types == ["uses_method", "compares_against"]
    assert output.edges[1].types == ["background"]
    with pytest.raises(ValidationError):
        ClassifyCitationsOutput.model_validate(
            {"edges": [{**GOOD_CITATIONS["edges"][0], "types": []}]}
        )
    with pytest.raises(ValidationError):
        ClassifyCitationsOutput.model_validate(
            {"edges": [{k: v for k, v in GOOD_CITATIONS["edges"][0].items() if k != "edge_id"}]}
        )
    with pytest.raises(ValidationError):
        ClassifyCitationsOutput.model_validate(
            {
                "edges": [
                    {
                        "edge_id": "x",
                        "types": ["uses_data"],
                        "confidence": 2.0,
                        "rationale": "r",
                    }
                ]
            }
        )


GOOD_ARTIFACTS: dict[str, Any] = {
    "artifacts": [
        {
            "reference": "https://github.com/org/repo",
            "kind": "code",
            "label": "implementation",
            "rationale": "'Code is available at github.com/org/repo'.",
        },
        {
            "reference": "https://github.com/cited/tool",
            "kind": "irrelevant",
            "label": None,
            "rationale": "Repository of a cited tool, not this paper's code.",
        },
    ]
}


def test_extract_artifacts_output_validates_kinds() -> None:
    output = ExtractArtifactsOutput.model_validate(GOOD_ARTIFACTS)
    assert output.artifacts[0].kind is LlmArtifactKind.CODE
    assert output.artifacts[1].kind is LlmArtifactKind.IRRELEVANT
    assert {k.value for k in LlmArtifactKind} == {"dataset", "code", "supplementary", "irrelevant"}
    with pytest.raises(ValidationError):
        ExtractArtifactsOutput.model_validate(
            {"artifacts": [{**GOOD_ARTIFACTS["artifacts"][0], "kind": "landing_url"}]}
        )
    with pytest.raises(ValidationError):
        ExtractArtifactsOutput.model_validate(
            {
                "artifacts": [
                    {k: v for k, v in GOOD_ARTIFACTS["artifacts"][0].items() if k != "reference"}
                ]
            }
        )


def test_output_model_for_maps_tasks() -> None:
    assert output_model_for(LlmTask.CLASSIFY_TYPE) is ClassifyTypeOutput
    assert output_model_for(LlmTask.SUMMARIZE_SECTION_NOTES) is SummarizeSectionNotesOutput
    assert output_model_for(LlmTask.CLASSIFY_CITATIONS) is ClassifyCitationsOutput
    assert output_model_for(LlmTask.EXTRACT_ARTIFACTS) is ExtractArtifactsOutput
    with pytest.raises(ValueError):
        output_model_for(LlmTask.SUMMARIZE)  # needs the paper's schema
    with pytest.raises(ValueError):
        output_model_for(LlmTask.EMBED)  # returns vectors
    assert output_model_for(LlmTask.SUMMARIZE, DEFAULT_PAPER_TYPES[0].summary_schema) is not None


def _assert_strict_friendly(schema: dict[str, Any], path: str = "$") -> None:
    """Every object schema must be closed (additionalProperties false) with all properties
    required, and no empty/unconstrained schema may appear anywhere."""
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


def test_output_model_json_schemas_are_strict_mode_friendly() -> None:
    for task in (
        LlmTask.CLASSIFY_TYPE,
        LlmTask.SUMMARIZE_SECTION_NOTES,
        LlmTask.CLASSIFY_CITATIONS,
        LlmTask.EXTRACT_ARTIFACTS,
    ):
        _assert_strict_friendly(output_model_for(task).model_json_schema())
    for paper_type in DEFAULT_PAPER_TYPES:
        _assert_strict_friendly(
            summarize_output_model(paper_type.summary_schema).model_json_schema()
        )
    merged = merged_summary_schema(
        PAPER_TYPES_BY_KEY["method"], [PAPER_TYPES_BY_KEY["observation"]]
    )
    _assert_strict_friendly(summarize_output_model(merged).model_json_schema())


def test_dynamic_summary_model_validates_against_the_type_schema() -> None:
    observation = PAPER_TYPES_BY_KEY["observation"]
    model = cast(Any, summarize_output_model(observation.summary_schema))
    fields_model = build_summary_fields_model(observation.summary_schema)
    assert set(fields_model.model_fields) == set(observation.summary_schema["properties"])

    good: dict[str, Any] = {
        "tldr": "We measured X in 40 samples and found Y.",
        "contributions": ["First measurement of Y"],
        "fields": {
            "system_or_sample": "40 adult mice",
            "what_was_measured": "locomotion",
            "data_collection": None,  # not reported -> null is allowed
            "key_findings": ["Y increased 2x (p<0.01)"],
            "novelty": None,
            "data_availability": "GSE123456",
            "caveats": "small sample",
        },
    }
    output = model.model_validate(good)
    assert output.fields.system_or_sample == "40 adult mice"
    assert output.fields.data_collection is None

    # a field of the wrong type is rejected
    with pytest.raises(ValidationError):
        model.model_validate({**good, "fields": {**good["fields"], "key_findings": "not a list"}})
    # an unknown field is rejected (extra="forbid")
    with pytest.raises(ValidationError):
        model.model_validate({**good, "fields": {**good["fields"], "invented": "x"}})
    # a missing field is rejected (all properties required)
    with pytest.raises(ValidationError):
        model.model_validate(
            {**good, "fields": {k: v for k, v in good["fields"].items() if k != "caveats"}}
        )
    # tldr/contributions are outside the type schema but required
    with pytest.raises(ValidationError):
        model.model_validate({k: v for k, v in good.items() if k != "tldr"})


def test_dynamic_summary_model_supports_nested_objects() -> None:
    method = PAPER_TYPES_BY_KEY["method"]
    model = cast(Any, summarize_output_model(method.summary_schema))
    good: dict[str, Any] = {
        "tldr": "t",
        "contributions": ["c"],
        "fields": {
            "problem": "p",
            "prior_limitations": None,
            "key_idea": "k",
            "approach": "a",
            "evaluation": {"datasets": ["ImageNet"], "baselines": ["ResNet"], "metrics": ["top-1"]},
            "results": "r",
            "limitations": None,
            "code_availability": "https://github.com/org/repo",
        },
    }
    output = model.model_validate(good)
    assert output.fields.evaluation is not None
    assert output.fields.evaluation.datasets == ["ImageNet"]
    with pytest.raises(ValidationError):
        model.model_validate(
            {**good, "fields": {**good["fields"], "evaluation": {"datasets": ["x"]}}}
        )


# --- seeded defaults on the migrated database (db) --------------------------------------------


async def _counts(session: AsyncSession) -> dict[str, int]:
    result = await session.execute(
        sa.text(
            "SELECT 'paper_types', count(*) FROM paper_types "
            "UNION ALL SELECT 'citation_types', count(*) FROM citation_types "
            "UNION ALL SELECT 'prompt_templates', count(*) FROM prompt_templates"
        )
    )
    return {str(name): int(count) for name, count in result}


@pytest.mark.db
async def test_migrations_0008_0011_and_0013_seed_the_defaults(db_session: AsyncSession) -> None:
    """``make test`` runs ``alembic upgrade head`` (chain ... -> 0007 -> 0009 -> 0008 -> 0010 ->
    0011 -> 0013), so the version-1 active default rows must be present in the test database -
    the six paper types and five templates of 0008, plus P1's ``experiment`` type and the
    classify_type template v2 of 0011, plus T31's five label/review templates of 0013."""
    counts = await _counts(db_session)
    assert counts == {
        "paper_types": 7,
        "citation_types": 7,
        "prompt_templates": 14,
    }  # + R6's check_references v3 (0018) + P1's label_paper v2 (0022) + C3's chat v1 (0026)

    paper_types = (
        await db_session.execute(
            sa.text("SELECT key, version, active, summary_schema FROM paper_types ORDER BY key")
        )
    ).all()
    assert [r[0] for r in paper_types] == sorted(DESIGN_PAPER_TYPE_KEYS)
    for row in paper_types:
        assert row[1] == 1 and row[2] is True
    method = next(r for r in paper_types if r[0] == "method")
    assert method[3]["title"] == "MethodSummary"
    experiment = next(r for r in paper_types if r[0] == "experiment")
    assert experiment[3]["title"] == "ExperimentSummary"

    citation_types = (
        (await db_session.execute(sa.text("SELECT key FROM citation_types ORDER BY key")))
        .scalars()
        .all()
    )
    assert set(citation_types) == DESIGN_CITATION_TYPE_KEYS

    # prompt_templates.task is T14's native ``llm_task`` enum, and the seeded rows cover every
    # chat task, with the full template text; classify_type additionally carries 0011's v2
    udt = await db_session.execute(
        sa.text(
            "SELECT udt_name FROM information_schema.columns "
            "WHERE table_name = 'prompt_templates' AND column_name = 'task'"
        )
    )
    assert udt.scalar_one() == "llm_task"
    templates = (
        await db_session.execute(
            sa.text(
                'SELECT task::text, version, active, length(system), length("user") '
                "FROM prompt_templates ORDER BY 1, 2"
            )
        )
    ).all()
    assert sorted(row[0] for row in templates) == sorted(
        [*SEEDED_CHAT_TASKS, "classify_type", "label_paper"]
    )  # classify_type v1+v2, label_paper v1+v2
    for row in templates:
        if row[0] == "chat":
            # 0026 seeds the chat prompt v1; compare with the imported template, never literals
            assert (row[1], row[2]) == (1, True)
            assert (row[3], row[4]) == (len(CHAT_TEMPLATE.system), len(CHAT_TEMPLATE.user))
            continue
        assert row[3] > 100 and row[4] > 100
        if row[0] == "classify_type":
            # 0011 activated v2 and deactivated the shipped v1
            assert (row[1], row[2]) in {(1, False), (2, True)}
        elif row[0] == "label_paper":
            # 0022 activated v2 and kept the shipped v1 inactive
            assert (row[1], row[2]) in {(1, False), (2, True)}
        elif row[0] == "check_references":
            # R6c: 0018 seeds the prompt directly at version 3 (active)
            assert (row[1], row[2]) == (3, True)
        else:
            assert row[1] == 1 and row[2] is True

    enum_labels = (
        (
            await db_session.execute(
                sa.text(
                    "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                    "WHERE t.typname = 'llm_task' ORDER BY e.enumsortorder"
                )
            )
        )
        .scalars()
        .all()
    )
    assert list(enum_labels) == PG_ENUMS["llm_task"] == [task.value for task in LlmTask]


@pytest.mark.db
async def test_ensure_defaults_is_idempotent_and_never_reactivates(
    db_session: AsyncSession,
) -> None:
    """Against the real 0007 tables (with the migration's seed rows deleted first, inside the test
    transaction): ensure_defaults re-inserts them (0008's version-1 rows plus 0011's ``experiment``
    type and classify_type v2, activated, plus 0013's five label/review templates), is a no-op on
    a second run, never re-activates a deactivated row, and re-inserts a deleted one."""
    await db_session.execute(prompt_templates_table.delete())
    await db_session.execute(citation_types_table.delete())
    await db_session.execute(paper_types_table.delete())
    assert await _counts(db_session) == {
        "paper_types": 0,
        "citation_types": 0,
        "prompt_templates": 0,
    }

    await ensure_defaults(db_session)
    counts = await _counts(db_session)
    assert counts == {
        "paper_types": 7,
        "citation_types": 7,
        "prompt_templates": 14,
    }  # + R6 (0018) + P1 (0022) + C3's chat v1 (0026)

    rows = default_seed_rows()
    stored = (
        await db_session.execute(
            sa.text("SELECT key, version, active FROM paper_types ORDER BY key")
        )
    ).all()
    assert [r[0] for r in stored] == sorted([r["key"] for r in rows.paper_types] + ["experiment"])
    assert all(r[1] == 1 and r[2] is True for r in stored)
    # 0011's template v2 is active, the shipped v1 inactive
    ct = (
        await db_session.execute(
            sa.text(
                "SELECT version, active FROM prompt_templates WHERE task = 'classify_type' "
                "ORDER BY version"
            )
        )
    ).all()
    assert ct == [(1, False), (2, True)]
    # R6c: 0018 seeds check_references directly at version 3, active
    cr = (
        await db_session.execute(
            sa.text(
                "SELECT version, active FROM prompt_templates WHERE task = 'check_references' "
                "ORDER BY version"
            )
        )
    ).all()
    assert cr == [(3, True)]

    # second run: no duplicates
    await ensure_defaults(db_session)
    counts = await _counts(db_session)
    assert counts == {
        "paper_types": 7,
        "citation_types": 7,
        "prompt_templates": 14,
    }  # + R6's check_references v3 (0018) + P1's label_paper v2 (0022)

    # a deactivated row stays deactivated
    await db_session.execute(
        paper_types_table.update().where(paper_types_table.c.key == "review").values(active=False)
    )
    await ensure_defaults(db_session)
    active = await db_session.execute(
        sa.text("SELECT active FROM paper_types WHERE key = 'review'")
    )
    assert active.scalar_one() is False
    counts = await _counts(db_session)
    assert counts["paper_types"] == 7

    # a deactivated template row is not re-activated either (here: the active v2)
    await db_session.execute(
        prompt_templates_table.update()
        .where(
            prompt_templates_table.c.task == LlmTask.CLASSIFY_TYPE,
            prompt_templates_table.c.version == 2,
        )
        .values(active=False)
    )
    await ensure_defaults(db_session)
    ct = (
        await db_session.execute(
            sa.text(
                "SELECT version, active FROM prompt_templates WHERE task = 'classify_type' "
                "ORDER BY version"
            )
        )
    ).all()
    assert ct == [(1, False), (2, False)]  # nothing re-activated: no active row is the shipped v1

    # a deleted row is re-inserted
    await db_session.execute(
        citation_types_table.delete().where(citation_types_table.c.key == "background")
    )
    await ensure_defaults(db_session)
    counts = await _counts(db_session)
    assert counts["citation_types"] == 7


def test_seed_clause_types_task_as_llm_task_enum() -> None:
    # the lightweight table clause must type `task` as T14's llm_task enum so inserts cast properly
    assert isinstance(LLM_TASK_ENUM, postgresql.ENUM)
    assert LLM_TASK_ENUM.name == "llm_task"
    assert list(LLM_TASK_ENUM.enums) == PG_ENUMS["llm_task"]


# --- migration 0008 up/down/up on a throwaway database ---------------------------------------


@pytest.mark.db
async def test_migration_0008_up_down_up(settings: Settings) -> None:
    """On a fresh database the chain ... -> 0007 -> 0009 -> 0008 -> ... -> 0013 runs: 0007 creates
    the tables and the ``llm_task`` enum, 0008 seeds the defaults, 0013 (T31) adds the five
    label/review templates. Downgrading to 0009 removes exactly the version-1 default rows;
    upgrading again brings them back."""
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    db_name = f"paperz_t17_mig_{uuid.uuid4().hex[:12]}"
    tmp_url = url.set(database=db_name).render_as_string(hide_password=False)
    env = {**os.environ, "PAPERZ_DATABASE_URL": tmp_url}

    async def admin(sql: str) -> None:
        engine = create_async_engine(admin_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(sa.text(sql))
        finally:
            await engine.dispose()

    async def alembic(*args: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            *args,
            cwd=BACKEND_DIR,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{out.decode()}"

    async def sql(query: str) -> list[Any]:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return list((await conn.execute(sa.text(query))).all())
        finally:
            await engine.dispose()

    await admin(f'CREATE DATABASE "{db_name}"')
    try:
        await alembic("upgrade", "head")
        # head is 0013: 0008 seeded the six types / five templates, 0011 added `experiment` and
        # the classify_type template v2 (activated, v1 deactivated), 0013 (T31) added the five
        # label/review templates
        assert await sql("SELECT count(*) FROM paper_types") == [(7,)]
        assert await sql("SELECT count(*) FROM citation_types") == [(7,)]
        assert await sql("SELECT count(*) FROM prompt_templates") == [
            (14,)
        ]  # + R6 (0018) + P1 (0022) + C3 (0026)
        assert [
            tuple(r)
            for r in await sql(
                "SELECT key FROM paper_types WHERE active AND version = 1 ORDER BY key"
            )
        ] == sorted((k,) for k in DESIGN_PAPER_TYPE_KEYS)
        tasks = [tuple(r) for r in await sql("SELECT task::text FROM prompt_templates ORDER BY 1")]
        assert tasks == sorted((t,) for t in [*SEEDED_CHAT_TASKS, "classify_type", "label_paper"])
        assert [
            tuple(r)
            for r in await sql(
                "SELECT version, active FROM prompt_templates "
                "WHERE task = 'classify_type' ORDER BY version"
            )
        ] == [(1, False), (2, True)]
        # prompt_templates.task uses the llm_task enum exactly as T14's 0007 created it
        assert await sql(
            "SELECT udt_name FROM information_schema.columns "
            "WHERE table_name = 'prompt_templates' AND column_name = 'task'"
        ) == [("llm_task",)]

        # downgrade 0008 -> 0009 removes exactly the defaults (the tables stay: they are 0007's);
        # 0011's downgrade runs first and removes what it inserted (experiment + template v2)
        await alembic("downgrade", "0009")
        assert await sql("SELECT count(*) FROM paper_types") == [(0,)]
        assert await sql("SELECT count(*) FROM citation_types") == [(0,)]
        assert await sql("SELECT count(*) FROM prompt_templates") == [(0,)]
        assert await sql("SELECT count(*) FROM pg_tables WHERE tablename = 'paper_types'") == [(1,)]

        # up again: the defaults are back
        await alembic("upgrade", "head")
        assert await sql("SELECT count(*) FROM paper_types") == [(7,)]
        assert await sql("SELECT count(*) FROM citation_types") == [(7,)]
        assert await sql("SELECT count(*) FROM prompt_templates") == [
            (14,)
        ]  # + R6 (0018) + P1 (0022) + C3 (0026)
    finally:
        await admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
