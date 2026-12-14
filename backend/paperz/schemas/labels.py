"""API schemas for labels, paper labels, the labelling settings and the labelling backfill
(design §4.5, §6.5c, §9.5, §11; follow-up round 2026-12-14: one label vocabulary, no pools).

The request/response models for the routes in :mod:`paperz.api.labels` and the label fields of
:mod:`paperz.schemas.papers`. The enums and limits are the frozen shared vocabulary of
:mod:`paperz.contracts.labels`; the paper-side projections
(:class:`~paperz.schemas.papers.PaperLabelOut`, :class:`~paperz.schemas.papers.LabeledPaperOut`,
...) live in :mod:`paperz.schemas.papers` so this module can import them without a circular
import (same direction as :mod:`paperz.schemas.queue`).

Permissions: labels (create, rename, describe, merge), paper labels (add/remove), the labelling
settings and the labelling backfill are for any signed-in user.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from paperz.contracts.labels import (
    LABELLING_GUIDANCE_MAX_CHARS,
    LABELLING_MAX_LABELS_MAX,
    LABELLING_MAX_LABELS_MIN,
    LabelCreatedBy,
)
from paperz.schemas.papers import LabeledPaperOut, PaperLabelOut

# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


class LabelOut(BaseModel):
    """One ``labels`` row of the vocabulary (design §4.5). ``aliases`` are the names kept by
    renames and merges (they resolve to this label when the LLM proposes them)."""

    id: UUID
    name: str
    description: str | None = None
    created_by: LabelCreatedBy
    created_from_paper_id: UUID | None = None
    """The paper whose labelling proposed this label, when ``created_by = llm``."""
    merged_into: UUID | None = None
    """Set when this label was merged into another one (design §9.5); merged labels are hidden
    from the list endpoints."""
    aliases: list[str] = Field(default_factory=list)
    paper_count: int = Field(default=0, ge=0)
    """How many library papers currently carry this label effectively."""
    created_at: datetime
    updated_at: datetime


class LabelListResponse(BaseModel):
    """A list of labels with their paper counts — ``GET /labels`` (the whole vocabulary, filtered
    and sorted, offset-paginated with ``total``) and ``GET /labels/recent`` (the recently created
    feed, newest first, cursor-paginated)."""

    items: list[LabelOut]
    total: int = Field(ge=0)
    """How many labels match the request (the whole filtered set, not just this page)."""
    next_cursor: str | None = None
    """Only set by the paginated ``GET /labels/recent`` feed."""


class LabelDetail(BaseModel):
    """``GET /labels/{label_id}``: the label with its papers (cursor-paginated on ``papers``),
    each with the assignment's source/confidence/rationale/basis."""

    label: LabelOut
    papers: list[LabeledPaperOut] = Field(default_factory=list)
    next_cursor: str | None = None


class LabelCreate(BaseModel):
    """``POST /labels`` body: create a label by hand in the vocabulary (``created_by = user``).
    409 when the vocabulary already has a label or alias with that name."""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class LabelUpdate(BaseModel):
    """``PATCH /labels/{label_id}`` body: rename and/or describe. A rename keeps the old name as
    an alias of the label (design §9.5)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class LabelMergeRequest(BaseModel):
    """``POST /labels/{label_id}/merge`` body (design §9.5): merge this label (X) into ``into``
    (Y) — any two labels. Repoints X's ``paper_labels`` to Y (human rows win on conflicts), adds
    X's names as aliases of Y, sets ``X.merged_into = Y``, appends X's review page to Y's revision
    history and marks Y for a full rebuild. 404 when ``into`` is unknown or merged itself;
    422 when ``into`` is X."""

    into: UUID


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


class PaperLabelAddRequest(BaseModel):
    """``POST /papers/{paper_id}/labels`` body: put a label on a paper as a human
    (``paper_labels`` row with ``source = human`` — reprocessing never removes it).

    Either ``label_id`` (an existing label) or ``name`` (create the label in the vocabulary,
    ``created_by = user``, and add it), optionally with a ``description`` for the new label."""

    label_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _either_existing_or_new(self) -> "PaperLabelAddRequest":
        if self.label_id is not None:
            if self.name is not None:
                raise ValueError("pass either label_id or name, not both")
            return self
        if self.name is None:
            raise ValueError("either label_id or name is required")
        return self


# --------------------------------------------------------------------------- labelling settings
# ---------------------------------------------------------------------------


class LabellingStatus(BaseModel):
    """``GET /labelling`` response: the ``labels.labelling`` setting plus the library's labelling
    coverage."""

    guidance: str
    """The labelling guidance rendered into the ``label_paper`` prompt."""
    max_labels_per_paper: int
    """The budget of one labelling call (at most this many labels per paper)."""
    version: int
    """The ``labels.labelling`` version; bumped on every real change, stored on every
    ``paper_labelings`` row — a labelling is current only when its version matches."""
    library_papers: int = Field(ge=0)
    """How many papers the library has."""
    current_papers: int = Field(ge=0)
    """How many library papers have a current labelling (model, prompt version, labelling version
    and basis all match)."""


class LabellingUpdate(BaseModel):
    """``PATCH /labelling`` body (every field optional). ``version`` bumps only when a value
    really changes; the change marks every labelling stale, so "Label existing papers" re-runs
    them."""

    guidance: str | None = Field(default=None, max_length=LABELLING_GUIDANCE_MAX_CHARS)
    max_labels_per_paper: int | None = Field(
        default=None, ge=LABELLING_MAX_LABELS_MIN, le=LABELLING_MAX_LABELS_MAX
    )


# --------------------------------------------------------------------------- labelling backfill
# ---------------------------------------------------------------------------


class LabelPapersRequest(BaseModel):
    """``POST /labelling/label-papers`` body: label the existing library papers whose labelling
    is not current (design §6.5c, labelling cost control).

    ``estimate_only=true`` returns the paper count and the cost estimate without enqueuing
    anything; ``estimate_only=false`` enqueues one ``reprocess`` queue item per paper restricted
    to the ``label`` analysis sub-step (``queue_items.analysis_substeps = [label]``, so the
    other sub-steps are not re-run), visible in the queue — one paper at a time."""

    estimate_only: bool = False


class LabelPapersResponse(BaseModel):
    """``POST /labelling/label-papers`` response."""

    estimate_only: bool
    papers: int = Field(ge=0)
    """How many papers the action covers (analyzed papers and abstract-only ``needs_pdf``
    papers with an abstract — the ones the labelling sub-step runs on)."""
    estimated_calls: int = Field(ge=0)
    """Estimated ``label_paper`` LLM calls (one per paper; the dedup tie-break calls are not
    counted). 0 when ``papers`` is 0. Only meaningful for estimates."""
    estimated_cost_usd: float | None = None
    """Estimated cost, from the observed average cost per ``label_paper`` call in ``llm_usage``;
    ``None`` when it cannot be estimated."""
    basis: str | None = None
    """How the estimate was computed, e.g. ``"12 papers x 1 call x 0.005 USD average cost per
    label_paper call (n=34 calls in llm_usage)"``."""
    enqueued: int | None = None
    """Set when ``estimate_only=false``: how many queue items were enqueued (equal to
    ``papers``)."""


__all__ = [
    "LabelCreate",
    "LabelDetail",
    "LabelListResponse",
    "LabelMergeRequest",
    "LabelOut",
    "LabelPapersRequest",
    "LabelPapersResponse",
    "LabelUpdate",
    "LabellingStatus",
    "LabellingUpdate",
    "PaperLabelAddRequest",
    "PaperLabelOut",
]
