"""Pydantic output models for the labelling and review-page LLM tasks (design §6.5c, §6.8, §12).

Same strict-mode rules as :mod:`paperz.schemas.llm_outputs`: ``extra="forbid"`` everywhere and
**no field defaults** — every property is required, "nothing applies" is an explicit empty list,
never an omitted key. Consumers: the LLM client (sends ``model_json_schema()`` as the response
format), the labelling sub-step, the review engine and the eval harness; dispatched by
:func:`paperz.schemas.llm_outputs.output_model_for`.

The models are static (no per-call enum): label names are validated against the vocabulary's
candidates by the caller (the labelling sub-step resolves them through aliases and
``merged_into``), and citation keys in the review Markdown are validated against the label's
papers by the review engine (unknown keys are stripped and logged) — the prompts forbid
inventing them.
"""

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ExistingLabelAssignment",
    "LabelDedupOutput",
    "LabelPaperOutput",
    "ProposedNewLabel",
    "ReviewNotesOutput",
    "ReviewRebuildOutput",
    "ReviewUpdateOutput",
]


class _StrictModel(BaseModel):
    """Base config for all LLM output models: reject unknown keys (strict-mode friendly)."""

    model_config = ConfigDict(extra="forbid")


class ExistingLabelAssignment(_StrictModel):
    """One existing label of the vocabulary assigned to the paper (``label_paper``)."""

    name: str = Field(
        min_length=1,
        description=(
            "A candidate label name or alias of the vocabulary, exactly as given in the prompt. "
            "Resolved through aliases and merges by the caller."
        ),
    )
    confidence: float = Field(
        ge=0.0, le=1.0, description="How well the paper matches the label, from the given evidence."
    )
    rationale: str = Field(
        min_length=1,
        description="ONE sentence quoting or closely paraphrasing the decisive evidence.",
    )


class ProposedNewLabel(_StrictModel):
    """A new label the LLM proposes to create (``label_paper``)."""

    name: str = Field(
        min_length=1,
        description=(
            "Short reusable label name in Title Case; must NOT duplicate a candidate name or "
            "alias and must not name a specific paper, author, dataset, or venue."
        ),
    )
    description: str = Field(
        min_length=1,
        description="What the label covers (shown in the UI and embedded for dedup).",
    )
    rationale: str = Field(
        min_length=1,
        description="Why no existing label fits this paper and the new one does.",
    )


class LabelPaperOutput(_StrictModel):
    """``label_paper`` (design §6.5c): the labels of the vocabulary that apply to one paper."""

    existing_labels: list[ExistingLabelAssignment] = Field(
        description=(
            "Candidate labels that apply; [] when none do. At most max_labels entries across "
            "both lists together."
        )
    )
    new_labels: list[ProposedNewLabel] = Field(
        description="New labels to create; [] when an existing label fits (prefer existing)."
    )


class LabelDedupOutput(_StrictModel):
    """``label_dedup``: are two labels of the vocabulary the same concept (§6.5c tie-break)."""

    same: bool = Field(description="True when both labels denote the same concept.")
    rationale: str = Field(
        min_length=1,
        description="One or two sentences naming the decisive evidence (descriptions, examples).",
    )


class _ReviewPageOutput(_StrictModel):
    """Shared shape of the two tasks that write a review page (design §6.8)."""

    content_md: str = Field(
        min_length=1,
        description=(
            "The full review page in Markdown. Cite papers only with the allowed "
            "[@citation_key]s given in the prompt."
        ),
    )
    change_summary: str = Field(
        min_length=1,
        description=(
            "2-4 sentences describing what was added or changed (kept in the revision history)."
        ),
    )


class ReviewUpdateOutput(_ReviewPageOutput):
    """``review_update``: incremental update of a label's page with newly labelled papers."""


class ReviewRebuildOutput(_ReviewPageOutput):
    """``review_rebuild``: full rebuild of a label's page composed from the cluster notes."""


class ReviewNotesOutput(_StrictModel):
    """``review_notes`` (full rebuild, map step): notes on one cluster of a label's papers."""

    notes_md: str = Field(
        min_length=1,
        description=(
            "Structured Markdown notes on the cluster: themes, methods, datasets and resources, "
            "key results, points of disagreement (grounded in the given edges)."
        ),
    )
    themes: list[str] = Field(
        description="The main themes of the cluster, one short phrase each; [] when none stand out."
    )
