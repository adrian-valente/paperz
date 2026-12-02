"""API schemas for label pools, labels, paper labels and the labelling backfill (design §4.5,
§6.5c, §9.5, §11; planning/2026-11-30-sprint-3.md T30).

This is the T30 API contract: complete, documented request/response models for the routes in
:mod:`paperz.api.labels` (stubs until T33 implements them) and the label fields of
:mod:`paperz.schemas.papers`. The enums and limits are the frozen shared vocabulary of
:mod:`paperz.contracts.labels`; the paper-side projections
(:class:`~paperz.schemas.papers.PaperLabelOut`, :class:`~paperz.schemas.papers.LabeledPaperOut`,
...) live in :mod:`paperz.schemas.papers` so this module can import them without a circular
import (same direction as :mod:`paperz.schemas.queue`).

Permissions (T30): pool create/update/archive are admin-only; labels (create, rename, describe,
merge), paper labels (add/remove) and the labelling backfill are for any signed-in user.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from paperz.contracts.labels import DEFAULT_MAX_LABELS_PER_PAPER, LabelCreatedBy
from paperz.schemas.papers import LabeledPaperOut, PaperLabelOut

# --------------------------------------------------------------------------- pools
# ---------------------------------------------------------------------------


class LabelPoolOut(BaseModel):
    """One ``label_pools`` row (design §4.5). ``version`` bumps when the description or guidance
    changes, which marks the pool's labellings stale (relabel is the manual bulk action,
    ``POST /label-pools/{id}/label-papers``)."""

    id: UUID
    name: str
    description: str | None = None
    guidance: str | None = None
    """Free-text guidance for the LLM labeller (prefer existing labels, naming style, ...)."""
    auto_label: bool = True
    """R3: whether the LLM labels this pool. ``false`` = **manual pool** (e.g. the seeded
    "My labels"): the LLM never assigns or creates its labels and never labels its papers — only
    humans put its labels on papers; its labelling is always current and the backfill refuses it
    (409). Changing the flag does not bump ``version``. Always sent by the API; the default only
    keeps the field optional for hand-written clients (like ``PaperListItem.citing_count``)."""
    max_labels_per_paper: int
    version: int
    archived_at: datetime | None = None
    """Set when the pool is archived: it stops receiving labellings; its labels stay."""
    label_count: int = Field(default=0, ge=0)
    """How many non-merged labels the pool currently holds."""
    created_at: datetime
    updated_at: datetime


class LabelPoolListResponse(BaseModel):
    items: list[LabelPoolOut]
    """All pools, active first, then archived (when ``include_archived``), ordered by name."""


class LabelPoolCreate(BaseModel):
    """``POST /label-pools`` body (admin). The pool starts empty at version 1: paperz starts
    with no pools (sprint-3 decision); the user creates them here (migration 0015 additionally
    seeds the manual pool "My labels")."""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    guidance: str | None = Field(default=None, max_length=8000)
    auto_label: bool = True
    """R3: ``false`` creates a **manual pool** — the LLM never labels it (no ``label_paper`` call,
    no ``paper_pool_labelings`` row, always current, backfill refuses it); only humans put its
    labels on papers."""
    max_labels_per_paper: int = Field(default=DEFAULT_MAX_LABELS_PER_PAPER, ge=1, le=50)


class LabelPoolUpdate(BaseModel):
    """``PATCH /label-pools/{pool_id}`` body (admin). Every field is optional.

    Changing ``description`` or ``guidance`` bumps the pool's ``version`` and marks its
    ``paper_pool_labelings`` stale (the labelling backfill re-runs them); changing ``name``,
    ``max_labels_per_paper`` or ``auto_label`` does not. 409 when the new name collides with
    another active pool."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    guidance: str | None = Field(default=None, max_length=8000)
    auto_label: bool | None = None
    """R3: switch between LLM-labelled and manual. Switching auto → manual stops future labelling
    but keeps the existing ``paper_pool_labelings``/``paper_labels`` rows; manual → auto resumes
    labelling (the pool's rows become stale on the next run only via the usual currency rule)."""
    max_labels_per_paper: int | None = Field(default=None, ge=1, le=50)


# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


class LabelOut(BaseModel):
    """One ``labels`` row (design §4.5). ``aliases`` are the names kept by renames and merges
    (they resolve to this label when the LLM proposes them)."""

    id: UUID
    pool_id: UUID
    name: str
    description: str | None = None
    created_by: LabelCreatedBy
    created_from_paper_id: UUID | None = None
    """The paper whose labelling proposed this label, when ``created_by = llm``."""
    merged_into: UUID | None = None
    """Set when this label was merged into another one (design §9.5); merged labels are hidden
    unless ``include_merged`` is passed."""
    aliases: list[str] = Field(default_factory=list)
    paper_count: int = Field(default=0, ge=0)
    """How many papers currently carry this label."""
    created_at: datetime
    updated_at: datetime


class LabelListResponse(BaseModel):
    """A list of labels with their paper counts — ``GET /label-pools/{pool_id}/labels`` (one
    pool, ordered by name) and ``GET /labels/recent`` (the recently created feed, newest first)."""

    items: list[LabelOut]
    next_cursor: str | None = None
    """Only set by the paginated ``GET /labels/recent`` feed."""


class LabelDetail(BaseModel):
    """``GET /labels/{label_id}``: the label with its papers (cursor-paginated on ``papers``),
    each with the assignment's source/confidence/rationale/basis."""

    label: LabelOut
    papers: list[LabeledPaperOut] = Field(default_factory=list)
    next_cursor: str | None = None


class LabelCreate(BaseModel):
    """``POST /labels`` body: create a label by hand in a pool (``created_by = user``).
    409 when the pool already has a label or alias with that name."""

    pool_id: UUID
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class LabelUpdate(BaseModel):
    """``PATCH /labels/{label_id}`` body: rename and/or describe. A rename keeps the old name as
    an alias of the label (design §9.5) and marks the label's review page for rebuild at the
    next scheduled run."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class LabelMergeRequest(BaseModel):
    """``POST /labels/{label_id}/merge`` body (design §9.5): merge this label (X) into ``into``
    (Y). Repoints X's ``paper_labels`` to Y (human rows win on conflicts), adds X's names as
    aliases of Y, sets ``X.merged_into = Y``, appends X's review page to Y's revision history
    and marks Y for a full rebuild. 404 when ``into`` is unknown or merged itself; 422 when
    ``into`` is X."""

    into: UUID


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


class PaperLabelAddRequest(BaseModel):
    """``POST /papers/{paper_id}/labels`` body: put a label on a paper as a human
    (``paper_labels`` row with ``source = human`` — reprocessing never removes it).

    Either ``label_id`` (an existing label) or ``pool_id`` + ``name`` (create the label in that
    pool, ``created_by = user``, and add it), optionally with a ``description`` for the new
    label."""

    label_id: UUID | None = None
    pool_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _either_existing_or_new(self) -> "PaperLabelAddRequest":
        if self.label_id is not None:
            if self.pool_id is not None or self.name is not None:
                raise ValueError("pass either label_id or pool_id+name, not both")
            return self
        if self.pool_id is None or self.name is None:
            raise ValueError("either label_id or pool_id+name is required")
        return self


# --------------------------------------------------------------------------- labelling backfill
# ---------------------------------------------------------------------------


class LabelPapersRequest(BaseModel):
    """``POST /label-pools/{pool_id}/label-papers`` body: label the existing library for this
    pool (design §6.5c, sprint-3 decision "labelling cost control").

    ``estimate_only=true`` returns the paper count and the cost estimate without enqueuing
    anything; ``estimate_only=false`` enqueues one ``reprocess`` queue item per paper restricted
    to the ``label`` analysis sub-step (``queue_items.analysis_substeps = [label]``, so the
    other sub-steps are not re-run), visible in the queue — one paper at a time."""

    estimate_only: bool = False


class LabelPapersResponse(BaseModel):
    """``POST /label-pools/{pool_id}/label-papers`` response."""

    estimate_only: bool
    papers: int = Field(ge=0)
    """How many papers the action covers (analyzed papers and abstract-only ``needs_pdf``
    papers with an abstract — the ones the labelling sub-step runs on)."""
    estimated_calls: int = Field(ge=0)
    """Estimated ``label_paper`` LLM calls (one per paper; the dedup tie-break calls are not
    counted). 0 when ``papers`` is 0. Only meaningful for estimates."""
    estimated_cost_usd: float | None = None
    """Estimated cost, from the observed median cost per ``label_paper`` call in ``llm_usage``
    (fallback constant before any data exists); ``None`` when it cannot be estimated."""
    basis: str | None = None
    """How the estimate was computed, e.g. ``"12 papers x 1 call x 0.005 USD median cost per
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
    "LabelPoolCreate",
    "LabelPoolListResponse",
    "LabelPoolOut",
    "LabelPoolUpdate",
    "LabelUpdate",
    "PaperLabelAddRequest",
    "PaperLabelOut",
]
