"""Shared vocabulary for the R6 reference reconciliation and LLM check (design §6.2-§6.4;
planning/2026-12-04-sprint-4.md, "Follow-up round R4-R7", rows References and Reference
display).

The deterministic layer (``paperz.references``) decides the clear cases - identifier
validation, parsing artifacts, confident pairings - and records every ambiguous item as a
**pending check** (``reference_checks``, see ``paperz.models.references``). The
``check_references`` analysis sub-step sends the pending items of one paper to the LLM in one
batched call (task ``LlmTask.CHECK_REFERENCES``) and applies the verdicts.

The enums here are the wire format of the ``reference_checks`` text columns (the columns are
plain text, like ``citations.sources``, so no new PG enum type is needed) and of the LLM
output schema (``paperz.schemas.llm_outputs_references``).
"""

from enum import StrEnum

__all__ = [
    "CHECKS_PER_CALL",
    "MAX_PENDING_CHECKS_PER_PAPER",
    "DifferentWorkBasis",
    "ReferenceCheckKind",
    "ReferenceCheckState",
    "ReferenceCheckVerdict",
    "ReferenceWorkKind",
    "basis_allows_unlink",
]


class ReferenceCheckKind(StrEnum):
    """What kind of ambiguity a pending check is about."""

    PAIR_MISMATCH = "pair_mismatch"
    """A Semantic Scholar link pairs with the reference as written (by identifier, title or
    author overlap), but title/authors disagree - same work or a wrong link?"""
    LINK_CHECK = "link_check"
    """An S2 link whose title is very short or generic, or looks like a venue/boilerplate, and
    which could not be paired confidently - is the link the cited work at all?"""
    ARTIFACT_CHECK = "artifact_check"
    """A GROBID entry in the artifact filter's gray zone (not clearly a table row / appendix
    text, not clearly a reference) - is it a reference?"""
    SEARCH_CHECK = "search_check"
    """A title-search candidate in the gray zone of the acceptance rules
    (``pipeline.reference_resolution``) - accept the match or leave the reference raw?"""


class ReferenceCheckState(StrEnum):
    """Lifecycle of one ``reference_checks`` row."""

    PENDING = "pending"
    """Recorded by the deterministic layer; the ``check_references`` sub-step decides it."""
    DECIDED = "decided"
    """The LLM verdict was recorded and applied. A re-parse supersedes only pending rows."""


class ReferenceCheckVerdict(StrEnum):
    """The LLM verdict of one check item (output schema of ``check_references``)."""

    SAME_WORK = "same_work"
    """The candidate is the work the reference cites: keep (or create) the link."""
    DIFFERENT_WORK = "different_work"
    """The candidate is a different work: remove the link, keep the reference as written (raw,
    with its URL)."""
    NOT_A_REFERENCE = "not_a_reference"
    """The written reference is not a reference at all (parsing artifact): delete the edge."""


class DifferentWorkBasis(StrEnum):
    """R6c: the **positive evidence** behind a ``different_work`` verdict - a ``link_check``
    unlinks its S2 edge only on one of the two allowed bases (see
    :func:`basis_allows_unlink`); absence of a matching written entry is never evidence
    against the link."""

    CONTRADICTING_WRITTEN_ENTRY = "contradicting_written_entry"
    """A written entry of the reference list whose title is equivalent or near-equivalent to
    the candidate's, but whose year/authors/venue/identifiers show another work."""
    IMPLAUSIBLE_CANDIDATE = "implausible_candidate"
    """The candidate on its own is implausible as a reference of the citing paper: a venue,
    volume, appendix/section, person or organization record, a placeholder ("[Et al].",
    "Paper", "Not applicable"), or a clearly unrelated field and era with nothing written that
    matches."""
    NONE = "none"
    """No different_work basis (the verdict is ``same_work`` or ``not_a_reference``, or the
    model stated no allowed basis - the link then stays)."""


def basis_allows_unlink(basis: str | DifferentWorkBasis | None) -> bool:
    """Whether a ``different_work`` verdict with this basis may unlink a ``link_check`` edge
    (R6c policy): only :data:`DifferentWorkBasis.CONTRADICTING_WRITTEN_ENTRY` (additionally
    guarded by a strong title match in ``paperz.references.apply``) and
    :data:`DifferentWorkBasis.IMPLAUSIBLE_CANDIDATE` carry positive evidence that the link is
    wrong."""
    if basis is None:
        return False
    try:
        return DifferentWorkBasis(str(basis)) in (
            DifferentWorkBasis.CONTRADICTING_WRITTEN_ENTRY,
            DifferentWorkBasis.IMPLAUSIBLE_CANDIDATE,
        )
    except ValueError:
        return False


class ReferenceWorkKind(StrEnum):
    """What kind of work a decided reference is (the ``kind`` output of ``check_references``)."""

    PAPER = "paper"
    BOOK = "book"
    REPORT = "report"
    SOFTWARE = "software"
    WEB = "web"
    DATASET = "dataset"
    OTHER = "other"


#: Items per batched ``check_references`` call (one call per paper, chunked when very many).
CHECKS_PER_CALL = 20

#: Safety cap on pending checks recorded for one paper by one reconciliation pass (a
#: pathological parse must not enqueue an unbounded LLM batch).
MAX_PENDING_CHECKS_PER_PAPER = 200
