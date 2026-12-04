"""API schemas for the live literature review pages (design §4.5, §6.8, §9.5, §11;
planning/2026-11-30-sprint-3.md T30, R2).

This is the API contract for the routes in :mod:`paperz.api.reviews`. Page routes live under
``/labels/{label_id}/review`` (design §11 sketch); the global review status under ``/reviews``.
The enums are the frozen shared vocabulary of :mod:`paperz.contracts.labels`.

Since R2, pages are built only on explicit request: there is no ``PUT /reviews/schedule`` route
and no schedule/next-run fields in the status anymore (the frozen
:class:`~paperz.contracts.labels.ReviewSchedule` stays in the contracts, unused).

Permissions: reading a page, its revisions, editing/restoring, rebuild and the status are for any
signed-in user.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from paperz.contracts.labels import ReviewAuthor, ReviewBuildMode, ReviewTrigger

# --------------------------------------------------------------------------- the page
# ---------------------------------------------------------------------------


class ReviewPageOut(BaseModel):
    """One label's live review page (``review_pages``, design §4.5/§6.8), as returned by
    ``GET /labels/{label_id}/review`` and after every save."""

    label_id: UUID
    has_page: bool = False
    """Whether the label has a review page (R2 opt-in): a page row with content, or one built at
    least once. ``false`` for a label whose page was never requested — the UI then offers
    "Create review page" instead of "Update now"."""
    content_md: str
    """The Markdown content; citations use ``[@citation_key]`` and render as hover cards
    linking to the paper (design §6.8)."""
    updated_at: datetime
    updated_by: ReviewAuthor
    """Who made the current revision: ``llm`` (a build) or ``user`` (an edit/restore)."""
    updated_by_user_id: UUID | None = None
    """The user who made the current revision, when ``updated_by = user``."""
    updated_by_model: str | None = None
    """The model that produced the current revision, when ``updated_by = llm``."""
    last_built_at: datetime | None = None
    """When the LLM last built (updated) the page."""
    built_through: datetime | None = None
    """Watermark: papers labelled before this are covered by the page (design §4.5)."""
    last_full_build_at: datetime | None = None
    papers_at_full_build: int | None = None
    """The label's paper count at the last full build; a rebuild is needed when the count has
    doubled since (``needs_full_rebuild``)."""
    needs_full_rebuild: bool = False
    """Set by a merge (or when the paper count doubled since the last full build): the next
    build should be a full rebuild, not incremental."""
    pending_papers: int = Field(default=0, ge=0)
    """How many of the label's papers were labelled (or relabelled) after ``built_through`` —
    the papers an incremental build would integrate."""


class ReviewPageUpdate(BaseModel):
    """``PUT /labels/{label_id}/review`` body: a human edit of the Markdown page (design §6.8
    "last write wins"). Every save creates a ``review_page_revisions`` row (trigger ``edit``).

    ``base_updated_at`` is optimistic concurrency: the ``updated_at`` the editor based its edit
    on. When the stored page was saved *after* ``base_updated_at`` by someone else (a newer
    revision exists), the save still wins but the response reports ``overwrote_newer = true``,
    so the UI can warn. An LLM build running at the same time is discarded instead (design §3:
    a human edit is never overwritten by a build)."""

    content_md: str = Field(min_length=1)
    base_updated_at: datetime | None = None


# --------------------------------------------------------------------------- revisions
# ---------------------------------------------------------------------------


class ReviewRevisionSummary(BaseModel):
    """One ``review_page_revisions`` row without its content (the paginated list)."""

    id: UUID
    label_id: UUID
    author: ReviewAuthor
    user_id: UUID | None = None
    """The user author, when ``author = user``."""
    trigger: ReviewTrigger
    model: str | None = None
    """The model that wrote the revision, when ``author = llm``."""
    change_summary: str | None = None
    """Sprint 4 (T48): the LLM build's own summary of what this revision changed, stored for LLM
    saves; ``None`` for human saves, restores and merges."""
    created_at: datetime


class ReviewRevisionOut(ReviewRevisionSummary):
    """One ``review_page_revisions`` row with its content (``GET .../revisions/{id}``)."""

    content_md: str


class ReviewRevisionListResponse(BaseModel):
    """``GET /labels/{label_id}/review/revisions``: the page's revision history, newest first,
    cursor-paginated, without content (fetch one revision for its content)."""

    items: list[ReviewRevisionSummary]
    next_cursor: str | None = None


class ReviewPageSaveResponse(BaseModel):
    """The result of a save (``PUT .../review``, ``POST .../restore``): the new revision, the
    updated page, and whether the save overwrote a newer revision."""

    revision: ReviewRevisionOut
    page: ReviewPageOut
    overwrote_newer: bool
    """True when ``base_updated_at`` was older than the page's previous ``updated_at`` — the
    editor based its edit on a stale page and a newer save was replaced."""


# --------------------------------------------------------------------------- rebuilds
# ---------------------------------------------------------------------------


class ReviewRebuildRequest(BaseModel):
    """``POST /labels/{label_id}/review/rebuild`` body: the "rebuild now" button (design §6.8).

    ``estimate_only=true`` returns the cost estimate of the build without running it;
    ``estimate_only=false`` defers the build as a job on the maintenance queue and returns its
    run id."""

    mode: ReviewBuildMode = ReviewBuildMode.INCREMENTAL
    estimate_only: bool = False


class ReviewRebuildResponse(BaseModel):
    """``POST /labels/{label_id}/review/rebuild`` response: an estimate, or the enqueued run."""

    estimate_only: bool
    mode: ReviewBuildMode
    papers: int | None = Field(default=None, ge=0)
    """How many of the label's papers the build covers (estimate only)."""
    estimated_calls: int | None = None
    """Estimated LLM calls: 1 for an incremental update, 1 + ceil(papers / 20) for a full
    rebuild (cluster notes + composition; estimate only)."""
    estimated_cost_usd: float | None = None
    """Estimated cost from the observed review-task costs in ``llm_usage`` (estimate only)."""
    basis: str | None = None
    """How the estimate was computed (estimate only)."""
    run_id: UUID | None = None
    """Set when ``estimate_only=false``: the ``review_build_runs`` row of the deferred build."""


# --------------------------------------------------------------------------- status
# ---------------------------------------------------------------------------


class ReviewBuildRunOut(BaseModel):
    """One ``review_build_runs`` row: one review build (a manual create/update/rebuild since R2;
    older rows may carry the ``nightly`` trigger)."""

    id: UUID
    trigger: ReviewTrigger
    started_at: datetime
    finished_at: datetime | None = None
    labels_built: int = Field(default=0, ge=0)
    labels_failed: int = Field(default=0, ge=0)
    cost_usd: float | None = None
    """The run's LLM cost (``llm_usage`` rows with ``label_id`` set); ``None`` when unknown."""
    error: str | None = None
    """Set when the run failed."""


class ReviewStatusOut(BaseModel):
    """``GET /reviews/status``: the last run, the labels pending an update, and the last run's
    cost (design §6.8, sprint-3 objective 8 — shown on the admin page). Since R2 there is no
    schedule: pages are built only on explicit request, so no next run is reported."""

    last_run: ReviewBuildRunOut | None = None
    labels_pending: int = Field(default=0, ge=0)
    """Labels with papers labelled after their ``built_through``, or flagged by a merge
    (``needs_full_rebuild``) — waiting for a manual update."""
    last_run_cost_usd: float | None = None
    """``cost_usd`` of ``last_run`` (None when there was no run yet)."""


__all__ = [
    "ReviewBuildRunOut",
    "ReviewPageOut",
    "ReviewPageSaveResponse",
    "ReviewPageUpdate",
    "ReviewRebuildRequest",
    "ReviewRebuildResponse",
    "ReviewRevisionListResponse",
    "ReviewRevisionOut",
    "ReviewRevisionSummary",
    "ReviewStatusOut",
]
