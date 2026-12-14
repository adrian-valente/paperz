"""Labels and live review pages (design §4.5, §6.5c, §6.8, §9.5).

Shared vocabulary for the schema, the API, the prompts, the labelling sub-step, the labels service,
the review engine and the frontend. The PG enum types that store these values are created by
migration 0012 from the members below (like every other contract enum, via
``paperz.models.enums.PG_ENUMS``).

Labels form **one library-wide vocabulary** (follow-up round 2026-12-14, migration 0022): there
are no pools, one ``label_paper`` call per paper labels it against the whole vocabulary, and the
``labels.labelling`` setting row holds the shared labelling configuration.

Settings shapes (:class:`ReviewSchedule`, :class:`LabelDedupThresholds`, :class:`LabellingSettings`)
are the values of the ``reviews.schedule``, ``labels.dedup`` and ``labels.labelling`` rows of the
runtime ``settings`` table; readers validate the stored JSON with these models and fall back to
the defaults below when the row is missing or invalid.
"""

from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

__all__ = [
    "DEFAULT_LABELLING_GUIDANCE",
    "DEFAULT_LABELS_TOP_K",
    "DEFAULT_MAX_LABELS_PER_PAPER",
    "LABELLING_GUIDANCE_MAX_CHARS",
    "LABELLING_MAX_LABELS_MAX",
    "LABELLING_MAX_LABELS_MIN",
    "REVIEW_CLUSTER_MAX_PAPERS",
    "LabelCreatedBy",
    "LabelDedupThresholds",
    "LabellingSettings",
    "PaperLabelSource",
    "ReviewAuthor",
    "ReviewBuildMode",
    "ReviewBuildState",
    "ReviewSchedule",
    "ReviewTrigger",
]


class LabelCreatedBy(StrEnum):
    """Who created a label: the LLM while labelling a paper, or a user."""

    LLM = "llm"
    USER = "user"


class PaperLabelSource(StrEnum):
    """Who put a label on a paper. Human rows are never modified by (re)labelling; a human row
    with ``rejected = true`` records that a user removed the label, and the LLM never re-adds it
    (design §3 "human overrides win")."""

    LLM = "llm"
    HUMAN = "human"


class ReviewAuthor(StrEnum):
    """Author of a review-page save (every save is a ``review_page_revisions`` row)."""

    LLM = "llm"
    USER = "user"


class ReviewTrigger(StrEnum):
    """Why a review-page revision was written."""

    NIGHTLY = "nightly"
    """Scheduled incremental update (design §6.8)."""
    MANUAL = "manual"
    """A user pressed "rebuild now" (incremental or full)."""
    AUTO_FULL = "auto_full"
    """Automatic full rebuild: the label's paper count doubled since the last full build."""
    MERGE = "merge"
    """A merge appended the merged label's page to this label's history (design §9.5)."""
    EDIT = "edit"
    """A human edit in the Markdown editor."""
    RESTORE = "restore"
    """A user restored an older revision."""


class ReviewBuildMode(StrEnum):
    INCREMENTAL = "incremental"
    """Current page + papers labelled since ``built_through`` -> updated page."""
    FULL = "full"
    """All of the label's papers (clustered for large labels) -> new page."""


class ReviewBuildState(StrEnum):
    """State of one review build (a whole nightly run, or one label within it)."""

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"
    """Nothing to do, or the LLM result was discarded because a human saved meanwhile."""
    FAILED = "failed"


DEFAULT_MAX_LABELS_PER_PAPER = 10
"""Default ``labels.labelling.max_labels_per_paper``: the budget of one labelling call."""

DEFAULT_LABELS_TOP_K = 150
"""Default ``labels.top_k``: above this many labels the ``label_paper`` call sends only the
top-K candidates by embedding similarity, plus the whole-word text matches and the top-K most
used labels (follow-up round 2026-12-14)."""

#: Maximum length of the ``labels.labelling`` guidance text.
LABELLING_GUIDANCE_MAX_CHARS = 2000

#: Bounds of ``labels.labelling.max_labels_per_paper``.
LABELLING_MAX_LABELS_MIN = 1
LABELLING_MAX_LABELS_MAX = 20

DEFAULT_LABELLING_GUIDANCE = (
    "Short, reusable names in Title Case (1-3 words) for a paper's main topics, methods, systems "
    "or resources. Prefer an existing label over proposing a new one; never name a specific paper, "
    "author, dataset or venue."
)
"""The default ``labels.labelling.guidance`` (seeded by migration 0022)."""


class LabellingSettings(BaseModel):
    """``settings['labels.labelling']``: the shared labelling configuration of the one
    library-wide label vocabulary (follow-up round 2026-12-14, seeded by migration 0022).

    ``version`` bumps whenever ``guidance`` or ``max_labels_per_paper`` really changes; it is
    stored on every ``paper_labelings`` row, so a bump makes every labelling out of date (the
    "Label existing papers" backfill re-runs them)."""

    guidance: str = Field(
        default=DEFAULT_LABELLING_GUIDANCE, max_length=LABELLING_GUIDANCE_MAX_CHARS
    )
    max_labels_per_paper: int = Field(
        default=DEFAULT_MAX_LABELS_PER_PAPER,
        ge=LABELLING_MAX_LABELS_MIN,
        le=LABELLING_MAX_LABELS_MAX,
    )
    version: int = Field(default=1, ge=1)


REVIEW_CLUSTER_MAX_PAPERS = 20
"""Full rebuilds of labels larger than this group papers into clusters of at most this size
(notes per cluster, then composition; design §6.8)."""


class ReviewSchedule(BaseModel):
    """``settings['reviews.schedule']``: when the nightly review build runs.

    The build runs at most once per local calendar day, at or after ``hour`` in ``timezone``,
    for labels with new papers since their last build (or a merge/rename). Changing the setting
    takes effect without a restart.
    """

    enabled: bool = True
    hour: int = Field(default=3, ge=0, le=23)
    timezone: str = "Europe/Paris"

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


class LabelDedupThresholds(BaseModel):
    """``settings['labels.dedup']``: cosine-similarity thresholds for a proposed new label
    against the **whole vocabulary** (every non-merged label and alias, follow-up round
    2026-12-14).

    ``>= auto_merge`` maps to the existing label; ``>= ask_llm`` asks the ``label_dedup`` task;
    below ``ask_llm`` the label is created.
    """

    auto_merge: float = Field(default=0.92, gt=0.0, le=1.0)
    ask_llm: float = Field(default=0.80, gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> "LabelDedupThresholds":
        if self.ask_llm > self.auto_merge:
            raise ValueError("ask_llm must not exceed auto_merge")
        return self
