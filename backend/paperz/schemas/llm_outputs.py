"""Pydantic output models for the LLM tasks (design §6.5, §12; planning T17).

Every LLM call is structured (``paperz.contracts.llm.LlmClient.complete_structured``): the client
sends the output model's JSON schema as the response format and validates the answer against the
model. The models here are therefore written for **strict JSON-schema mode**:

- ``extra="forbid"`` everywhere, so the schema carries ``additionalProperties: false``;
- **no field defaults**: every property is required. "Not reported" is expressed as an explicit
  ``null`` (``T | None`` without a default renders as ``anyOf: [T, null]`` in the required list,
  which strict mode accepts), never as an omitted key;
- no unconstrained dicts: ``dict[str, Any]`` would render as an empty schema ``{}``. The one task
  whose output is type-directed (``summarize``) therefore does **not** ship a static ``fields``
  dict model; instead :func:`summarize_output_model` builds the model dynamically from the paper
  type's ``summary_schema`` with :func:`pydantic.create_model`, so every field is a typed,
  described, required property. The caller (T21a) passes the effective primary type's schema plus
  the secondary types' ``secondary_fields`` (merged by
  ``paperz.llm.defaults.merged_summary_schema``).

Field-level ``description``s are taken from the type's schema properties, so the response schema
the model sees carries the same labels/tooltips the frontend renders.

Consumers: T16 (sends ``output_model.model_json_schema()``), T21a/T21b (pass the model — the
classification models are built per call with the active taxonomy keys as a ``Literal`` enum,
see :func:`classify_type_output_model` / :func:`classify_citations_output_model`), T17's eval
harness and tests (validate with ``FakeLlmClient``).
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, create_model

from paperz.contracts.domain import LlmTask
from paperz.schemas.llm_outputs_labels import (
    LabelDedupOutput,
    LabelPaperOutput,
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)
from paperz.schemas.llm_outputs_references import CheckReferencesOutput


class _StrictModel(BaseModel):
    """Base config for all LLM output models: reject unknown keys (strict-mode friendly)."""

    model_config = ConfigDict(extra="forbid")


class ClassifyTypeOutput(_StrictModel):
    """``classify_type`` (design §6.5a): the paper's type. ``primary_type``/``secondary_types``
    are **keys** of the active ``paper_types`` rows rendered into the prompt; validating them
    against the taxonomy is the caller's job (admins can add types, so they cannot be a static
    Literal here)."""

    primary_type: str = Field(
        min_length=1,
        description="Key of the primary paper type, exactly as given in the taxonomy.",
    )
    secondary_types: list[str] = Field(
        description="Keys of up to two secondary paper types; [] when none apply.",
    )
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence in the primary type, 0-1.")
    rationale: str = Field(
        min_length=1,
        description=(
            "One sentence naming the evidence (a phrase from the title/abstract/intro) "
            "that decides the type."
        ),
    )


class SectionNotes(_StrictModel):
    """One section of a ``summarize_section_notes`` answer: the model echoes the section so the
    reduce step can align notes with sections."""

    ordinal: int = Field(description="Ordinal of the input section, echoed unchanged.")
    heading: str = Field(description="Heading of the input section, echoed unchanged.")
    notes: list[str] = Field(
        min_length=1,
        description=(
            "Up to max_notes_per_section key points of the section: concrete claims, numbers, "
            "datasets, methods, with short quoted evidence."
        ),
    )


class SummarizeSectionNotesOutput(_StrictModel):
    """``summarize_section_notes`` (map step of the map-reduce summary, design §6.5b)."""

    sections: list[SectionNotes] = Field(min_length=1)


class CitationEdgeClassification(_StrictModel):
    """One edge of a ``classify_citations`` batch (design §6.5d): multi-label types per edge, each
    edge identified by the ``edge_id`` the prompt assigned and the answer must echo."""

    edge_id: str = Field(min_length=1, description="The edge id from the input, echoed unchanged.")
    types: list[str] = Field(
        min_length=1,
        description=(
            "One or more citation type keys (multi-label); ['background'] with low confidence "
            "when the edge cannot be judged."
        ),
    )
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence in the assigned types, 0-1.")
    rationale: str = Field(
        min_length=1,
        description=(
            "One or two sentences quoting or paraphrasing the context sentence(s) "
            "that justify the types."
        ),
    )


class ClassifyCitationsOutput(_StrictModel):
    """``classify_citations``: a batch of ~20 edges (design §6.5d)."""

    edges: list[CitationEdgeClassification] = Field(min_length=1)


class LlmArtifactKind(StrEnum):
    """Classification of one artifact candidate in the ``extract_artifacts`` pass (design §6.4).
    ``IRRELEVANT`` marks hits the paper does not itself provide (e.g. a cited tool's repository);
    T21b drops those instead of storing them. Mapped onto ``ArtifactKind`` when storing."""

    DATASET = "dataset"
    CODE = "code"
    SUPPLEMENTARY = "supplementary"
    IRRELEVANT = "irrelevant"


class ExtractedArtifact(_StrictModel):
    """One artifact candidate of the ``extract_artifacts`` pass."""

    reference: str = Field(
        min_length=1,
        description=(
            "The URL or accession exactly as it appears in the input "
            "(regex hit or availability section)."
        ),
    )
    kind: LlmArtifactKind = Field(
        description="What the paper itself provides through this reference."
    )
    label: str | None = Field(
        description=(
            "Short human-readable label (dataset name, repository purpose); "
            "null when there is none."
        )
    )
    rationale: str = Field(
        min_length=1,
        description=(
            "One sentence quoting the availability text or context that justifies "
            "the classification."
        ),
    )


class ExtractArtifactsOutput(_StrictModel):
    """``extract_artifacts`` (design §6.4, LLM pass over availability sections + regex hits)."""

    artifacts: list[ExtractedArtifact] = Field(min_length=1)


# --- dynamic summary model (type-directed) --------------------------------------------------


def _python_type(prop: Mapping[str, Any], model_name: str) -> Any:
    """Map one JSON-schema property to a Python type, recursively.

    Supports ``string``/``integer``/``number``/``boolean``/``array``/``object``, nullable unions
    (``"type": ["string", "null"]`` → ``str | None``) and ``enum`` (→ ``Literal[...]``). Anything
    unrecognized falls back to ``str`` so the generated schema never contains an unconstrained
    ``{}`` (strict mode rejects those).
    """
    if "enum" in prop:
        values = tuple(prop["enum"])
        return cast(Any, Literal[values])  # dynamic Literal; runtime-valid, invisible to mypy
    declared = prop.get("type")
    if isinstance(declared, list):
        non_null = next((t for t in declared if t != "null"), "string")
        return _python_type({**prop, "type": non_null}, model_name) | None
    schema_type = declared or ("object" if "properties" in prop else "string")
    if schema_type == "string":
        return str
    if schema_type == "integer":
        return int
    if schema_type == "number":
        return float
    if schema_type == "boolean":
        return bool
    if schema_type == "array":
        item_type = _python_type(prop.get("items", {}), f"{model_name}Item")
        return list[item_type]  # type: ignore[valid-type]  # dynamic item type from the schema
    if schema_type == "object":
        return _object_model(prop, model_name)
    return str


def _object_model(prop: Mapping[str, Any], model_name: str) -> type[BaseModel]:
    """Build a nested model from an object property. Every property becomes a **required,
    nullable** field (``T | None`` without default): strict mode wants all keys present, and
    "not reported" is expressed as null."""
    properties = prop.get("properties", {})
    fields: dict[str, Any] = {}
    for name, sub_prop in properties.items():
        field_type = _python_type(sub_prop, f"{model_name}_{name}") | None
        fields[name] = (field_type, Field(description=sub_prop.get("description")))
    return create_model(
        model_name,
        __config__=ConfigDict(extra="forbid"),
        **fields,
    )


def build_summary_fields_model(summary_schema: Mapping[str, Any]) -> type[BaseModel]:
    """Build the ``fields`` model of a type-directed summary from the paper type's
    ``summary_schema`` (a JSON schema object, design §4.4/§6.5)."""
    model_name = str(summary_schema.get("title", "SummaryFields"))
    return _object_model(summary_schema, model_name)


def summarize_output_model(
    summary_schema: Mapping[str, Any],
    *,
    model_name: str = "SummarizeOutput",
) -> type[BaseModel]:
    """The ``summarize`` output model for one paper: the generic wrapper (``tldr``,
    ``contributions``, ``fields``) with ``fields`` built dynamically from the paper's effective
    ``summary_schema`` (primary type's schema + secondary types' ``secondary_fields``)."""
    fields_model = build_summary_fields_model(summary_schema)
    return create_model(
        model_name,
        __config__=ConfigDict(extra="forbid"),
        tldr=(
            str,
            Field(
                min_length=1,
                description="At most two sentences: what the paper does and what it contributes.",
            ),
        ),
        contributions=(
            list[str],
            Field(min_length=1, description="The 1-5 main contributions, one short bullet each."),
        ),
        fields=(
            fields_model,
            Field(
                description=(
                    "The type-directed summary fields; null for anything the paper does not report."
                )
            ),
        ),
    )


# --- taxonomy-enum output models (structured output cannot produce unknown keys) --------------


def _literal_of(keys: Sequence[str]) -> Any:
    """A dynamic ``Literal[...]`` over ``keys`` (deduplicated, order kept)."""
    values = tuple(dict.fromkeys(keys))
    if not values:
        raise ValueError("at least one taxonomy key is required to build an enum output model")
    return cast(Any, Literal[values])  # dynamic Literal; runtime-valid, invisible to mypy


def classify_type_output_model(paper_type_keys: Sequence[str]) -> type[BaseModel]:
    """The ``classify_type`` output model for one call, with the **active paper-type keys as a
    ``Literal`` enum**: ``primary_type`` must be one of them and ``secondary_types`` a list of
    them, so strict structured output cannot produce an unknown key (the free-string static
    :class:`ClassifyTypeOutput` is kept for the eval harness; the sub-step builds this per-call
    model from the live taxonomy). Same strict-mode rules: ``extra="forbid"``, every field
    required, no defaults."""
    key_literal = _literal_of(paper_type_keys)
    return create_model(
        "ClassifyTypeOutput",
        __config__=ConfigDict(extra="forbid"),
        primary_type=(
            key_literal,
            Field(description="Key of the primary paper type, exactly as given in the taxonomy."),
        ),
        secondary_types=(
            list[key_literal],  # type: ignore[valid-type]  # dynamic Literal item type
            Field(description="Keys of up to two secondary paper types; [] when none apply."),
        ),
        confidence=(
            float,
            Field(ge=0.0, le=1.0, description="Confidence in the primary type, 0-1."),
        ),
        rationale=(
            str,
            Field(
                description=(
                    "One sentence naming the evidence (a phrase from the title/abstract/intro) "
                    "that decides the type."
                )
            ),
        ),
    )


def classify_citations_output_model(citation_type_keys: Sequence[str]) -> type[BaseModel]:
    """The ``classify_citations`` output model for one call, with the **active citation-type keys
    as a ``Literal`` enum** on each edge's ``types`` list, so structured output cannot produce an
    unknown citation type (same strict-mode rules as the static :class:`ClassifyCitationsOutput`,
    which is kept for the eval harness)."""
    key_literal = _literal_of(citation_type_keys)
    edge_model = create_model(
        "CitationEdgeClassification",
        __config__=ConfigDict(extra="forbid"),
        edge_id=(str, Field(description="The edge id from the input, echoed unchanged.")),
        types=(
            list[key_literal],  # type: ignore[valid-type]  # dynamic Literal item type
            Field(
                description=(
                    "One or more citation type keys (multi-label); ['background'] with low "
                    "confidence when the edge cannot be judged."
                )
            ),
        ),
        confidence=(
            float,
            Field(ge=0.0, le=1.0, description="Confidence in the assigned types, 0-1."),
        ),
        rationale=(
            str,
            Field(
                description=(
                    "One or two sentences quoting or paraphrasing the context sentence(s) "
                    "that justify the types."
                )
            ),
        ),
    )
    return create_model(
        "ClassifyCitationsOutput",
        __config__=ConfigDict(extra="forbid"),
        edges=(list[edge_model], Field(min_length=1)),
    )


def output_model_for(
    task: LlmTask,
    summary_schema: Mapping[str, Any] | None = None,
    *,
    paper_type_keys: Sequence[str] | None = None,
    citation_type_keys: Sequence[str] | None = None,
) -> type[BaseModel]:
    """The output model a caller passes to ``LlmClient.complete_structured`` for ``task``.
    ``summarize`` needs the paper's effective ``summary_schema``; ``embed`` has no output model
    (it returns vectors). Pass the active taxonomy keys to get the enum-constrained models
    (:func:`classify_type_output_model` / :func:`classify_citations_output_model`); without them
    the static free-string models are returned (eval harness)."""
    if task is LlmTask.CLASSIFY_TYPE:
        return (
            classify_type_output_model(paper_type_keys) if paper_type_keys else ClassifyTypeOutput
        )
    if task is LlmTask.SUMMARIZE_SECTION_NOTES:
        return SummarizeSectionNotesOutput
    if task is LlmTask.CLASSIFY_CITATIONS:
        return (
            classify_citations_output_model(citation_type_keys)
            if citation_type_keys
            else ClassifyCitationsOutput
        )
    if task is LlmTask.EXTRACT_ARTIFACTS:
        return ExtractArtifactsOutput
    if task is LlmTask.LABEL_PAPER:
        return LabelPaperOutput
    if task is LlmTask.LABEL_DEDUP:
        return LabelDedupOutput
    if task is LlmTask.REVIEW_UPDATE:
        return ReviewUpdateOutput
    if task is LlmTask.REVIEW_NOTES:
        return ReviewNotesOutput
    if task is LlmTask.REVIEW_REBUILD:
        return ReviewRebuildOutput
    if task is LlmTask.CHECK_REFERENCES:
        return CheckReferencesOutput
    if task is LlmTask.SUMMARIZE:
        if summary_schema is None:
            raise ValueError("summarize needs the paper's effective summary_schema")
        return summarize_output_model(summary_schema)
    raise ValueError(f"task {task} has no structured output model (embed returns vectors)")
