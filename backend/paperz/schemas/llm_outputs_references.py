"""Pydantic output models for the R6 ``check_references`` LLM task (design §6.4 step 3, §6.5,
§12; planning/2026-12-04-sprint-4.md "Follow-up round R4-R7", row References).

Same strict-mode rules as :mod:`paperz.schemas.llm_outputs`: ``extra="forbid"`` everywhere and
**no field defaults** - every property is required. The verdict and work-kind enums are the
ones of :mod:`paperz.contracts.references`, so the response schema constrains them natively.
Dispatched by :func:`paperz.schemas.llm_outputs.output_model_for`.
"""

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.references import (
    DifferentWorkBasis,
    ReferenceCheckVerdict,
    ReferenceWorkKind,
)

__all__ = ["CheckReferencesItemOutput", "CheckReferencesOutput"]


class _StrictModel(BaseModel):
    """Base config for all LLM output models: reject unknown keys (strict-mode friendly)."""

    model_config = ConfigDict(extra="forbid")


class CheckReferencesItemOutput(_StrictModel):
    """One item of a ``check_references`` batch: the verdict for the echoed ``item_id``."""

    item_id: str = Field(min_length=1, description="The item id from the input, echoed unchanged.")
    verdict: ReferenceCheckVerdict = Field(
        description=(
            "same_work: the candidate is the work the reference cites (keep/create the link); "
            "different_work: the candidate is a different work (remove the link, keep the "
            "reference as written); not_a_reference: the written reference is not a reference "
            "at all (a parsing artifact - delete it)."
        )
    )
    basis: DifferentWorkBasis = Field(
        description=(
            "R6c: the positive evidence behind the verdict. different_work requires one of: "
            "contradicting_written_entry - a written entry of the reference list whose title is "
            "equivalent/near-equivalent to the candidate's but whose year/authors/venue/"
            "identifiers show another work; implausible_candidate - the candidate on its own "
            "is implausible as a reference of this paper (venue, volume, appendix/section, "
            "person or organization record, placeholder like '[Et al].'/'Paper', or a clearly "
            "unrelated field and era with nothing written that matches). none for same_work / "
            "not_a_reference, or when there is no such evidence - the link then stays."
        )
    )
    kind: ReferenceWorkKind = Field(
        description=(
            "What kind of work the reference is. Blog posts, documentation, press articles, "
            "software repositories and datasets cited with a link are legitimate references."
        )
    )
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence in the verdict, 0-1.")
    reason: str = Field(
        min_length=1,
        description=(
            "ONE sentence naming the decisive evidence (title wording, authors, venue, link) - "
            "or, for not_a_reference, what the text actually is (table row, appendix prompt, "
            "author list)."
        ),
    )


class CheckReferencesOutput(_StrictModel):
    """``check_references``: one batched call over one paper's ambiguous reference items."""

    items: list[CheckReferencesItemOutput] = Field(min_length=1)
