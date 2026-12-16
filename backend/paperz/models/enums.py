"""Native Postgres enum types used by the schema.

The values are imported from the frozen contracts (``paperz.contracts.domain``,
``paperz.contracts.pipeline.StepName``, ``paperz.contracts.sources.IdKind``,
``paperz.contracts.analysis.AnalysisSubstepName``, ``paperz.contracts.labels``) and are never
duplicated as string literals: migration ``0002`` builds the ``CREATE TYPE`` statements from the
same enums, so model, migration and contract can never drift apart. ``ReadStatus`` is the one
enum the contracts do not define (design §4.6 ``user_paper_state.read_status``); it lives here
next to the others.

The parsing and analysis types (``section_kind``, ``classification_source``, ``llm_task``, design
§4.2-§4.4) were added to ``PG_ENUMS`` later: migration 0002 creates them on fresh databases (it
reads this module at run time), and migration ``0007`` creates them only when missing (a guarded
``DO`` block, because PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``) for databases that were
migrated before it, so the upgrade path works everywhere.

The label and review types (``label_created_by``, ``paper_label_source``, ``review_author``,
``review_trigger``, ``review_build_mode``, ``review_build_state`` from
``paperz.contracts.labels``, and ``analysis_substep`` from ``paperz.contracts.analysis``, design
§4.5/§6.5c/§6.8) were added the same way: migration 0002 creates them on fresh databases, and
migration ``0012`` re-creates them only when missing (guarded ``DO`` block) for databases migrated
before it. ``llm_task`` and ``setting_key`` additionally gain their label/review *values* in 0012
via ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` (autocommit block), for databases whose types were
created before the contracts gained those values.

The annotation type (``annotation_color`` from ``paperz.contracts.annotations``, design §4.6/§9.3)
was added the same way: migration 0002 creates it on fresh databases, and migration ``0016``
re-creates it only when missing (guarded ``DO`` block) for databases migrated before it.

The raw-edge search status (``reference_search_status`` from migration 0023, follow-up round
2026-12-14) follows the same pattern: 0002 creates the type on fresh databases, and 0023
re-creates it only when missing for databases migrated before it.

The chat types (``chat_scope``, ``chat_turn_status``, ``chat_proposal_status``,
``chat_proposal_mode`` from ``paperz.contracts.chat``, sprint 7) follow the same pattern: 0002
creates them on fresh databases, and migration ``0026`` re-creates them only when missing for
databases migrated before it.
"""

from enum import StrEnum

import sqlalchemy as sa

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.chat import ChatScope, ProposalMode, ProposalStatus, TurnStatus
from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SectionKind,
    SettingKey,
    SourceName,
    UserRole,
)
from paperz.contracts.labels import (
    LabelCreatedBy,
    PaperLabelSource,
    ReviewAuthor,
    ReviewBuildMode,
    ReviewBuildState,
    ReviewTrigger,
)
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import IdKind


class ReadStatus(StrEnum):
    """design §4.6 ``user_paper_state.read_status`` (no contract enum exists for it)."""

    UNREAD = "unread"
    SKIMMED = "skimmed"
    READ = "read"


class ReferenceSearchStatus(StrEnum):
    """``citations.search_status`` of a raw (unresolved) edge — where the background
    ``reference-search`` job stands with it (migration 0023, follow-up round 2026-12-14). The
    contracts do not define it, so it lives here next to :class:`ReadStatus`.

    ``NULL`` means "not a searchable raw edge": linked edges, and raw edges of non-library papers
    stored before 0023."""

    PENDING = "pending"
    """Waiting for the background title search (or the identifier retry)."""
    NO_MATCH = "no_match"
    """Searched (S2, then Crossref) with no confident match — or the attempt cap was reached."""
    WEB = "web"
    """A web reference (non-scholarly link, not a PDF): never searched."""
    NOT_SEARCHABLE = "not_searchable"
    """No plausible title to search with."""


class ExplorationRunState(StrEnum):
    """Legacy enum of the dropped ``exploration_runs`` table (sprint 6, migration 0020). The
    contracts no longer define it (the model is gone), but migration 0002 still creates the
    type from ``PG_ENUMS`` on fresh databases — 0020 drops it right after."""

    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    DONE = "done"


def pg_enum[StrEnumT: StrEnum](enum_cls: type[StrEnumT], name: str) -> sa.Enum:
    """A native Postgres enum that persists the enum *values* (``"queued"``), not the Python
    member names (``"QUEUED"``)."""
    return sa.Enum(
        enum_cls,
        name=name,
        native_enum=True,
        values_callable=lambda cls: [member.value for member in cls],
    )


paper_status = pg_enum(PaperStatus, "paper_status")
pdf_status = pg_enum(PdfStatus, "pdf_status")
queue_item_state = pg_enum(QueueItemState, "queue_item_state")
queue_item_kind = pg_enum(QueueItemKind, "queue_item_kind")
# Legacy (migration 0002 creates the type on fresh databases; 0020 drops it with the table).
exploration_run_state = pg_enum(ExplorationRunState, "exploration_run_state")
artifact_kind = pg_enum(ArtifactKind, "artifact_kind")
source_name = pg_enum(SourceName, "source_name")
user_role = pg_enum(UserRole, "user_role")
setting_key = pg_enum(SettingKey, "setting_key")
step_name = pg_enum(StepName, "step_name")
id_kind = pg_enum(IdKind, "id_kind")
read_status = pg_enum(ReadStatus, "read_status")
# Migration 0023: the search status of a raw (unresolved) citation edge.
reference_search_status = pg_enum(ReferenceSearchStatus, "reference_search_status")

# Parsing and analysis (design §4.2-§4.4; migration 0007).
section_kind = pg_enum(SectionKind, "section_kind")
classification_source = pg_enum(ClassificationSource, "classification_source")
llm_task = pg_enum(LlmTask, "llm_task")

# Labels and review pages (design §4.5, §6.5c, §6.8; migration 0012), plus the analysis sub-step
# enum used by ``queue_items.analysis_substeps``.
label_created_by = pg_enum(LabelCreatedBy, "label_created_by")
paper_label_source = pg_enum(PaperLabelSource, "paper_label_source")
review_author = pg_enum(ReviewAuthor, "review_author")
review_trigger = pg_enum(ReviewTrigger, "review_trigger")
review_build_mode = pg_enum(ReviewBuildMode, "review_build_mode")
review_build_state = pg_enum(ReviewBuildState, "review_build_state")
analysis_substep = pg_enum(AnalysisSubstepName, "analysis_substep")

# The annotation highlight palette (design §4.6/§9.3). 0002 creates the type on fresh databases;
# 0016 re-creates it when missing.
annotation_color = pg_enum(AnnotationColor, "annotation_color")

# Chat (sprint 7, migration 0026): the four chat enums of the frozen contracts. 0002 creates
# the types on fresh databases; 0026 re-creates them when missing.
chat_scope = pg_enum(ChatScope, "chat_scope")
chat_turn_status = pg_enum(TurnStatus, "chat_turn_status")
chat_proposal_status = pg_enum(ProposalStatus, "chat_proposal_status")
chat_proposal_mode = pg_enum(ProposalMode, "chat_proposal_mode")

#: All PG enum types of the schema, name -> allowed values (in contract order).
#: Migration 0002 creates exactly these types on a fresh database; migrations 0007, 0012, 0016,
#: 0023 and 0026 re-create the ones they introduced when missing (guarded ``DO`` block) for
#: databases migrated before them, and 0012/0017/0018/0025 add enum *values* with
#: ``ALTER TYPE ... ADD VALUE IF NOT EXISTS``.
PG_ENUMS: dict[str, list[str]] = {
    "paper_status": [member.value for member in PaperStatus],
    "pdf_status": [member.value for member in PdfStatus],
    "queue_item_state": [member.value for member in QueueItemState],
    "queue_item_kind": [member.value for member in QueueItemKind],
    # Legacy: 0002 creates the type on fresh databases, 0020 drops it with the table.
    "exploration_run_state": [member.value for member in ExplorationRunState],
    "artifact_kind": [member.value for member in ArtifactKind],
    "source_name": [member.value for member in SourceName],
    "user_role": [member.value for member in UserRole],
    "setting_key": [member.value for member in SettingKey],
    "step_name": [member.value for member in StepName],
    "id_kind": [member.value for member in IdKind],
    "read_status": [member.value for member in ReadStatus],
    # Migration 0023: raw-edge search status.
    "reference_search_status": [member.value for member in ReferenceSearchStatus],
    "section_kind": [member.value for member in SectionKind],
    "classification_source": [member.value for member in ClassificationSource],
    "llm_task": [member.value for member in LlmTask],
    "label_created_by": [member.value for member in LabelCreatedBy],
    "paper_label_source": [member.value for member in PaperLabelSource],
    "review_author": [member.value for member in ReviewAuthor],
    "review_trigger": [member.value for member in ReviewTrigger],
    "review_build_mode": [member.value for member in ReviewBuildMode],
    "review_build_state": [member.value for member in ReviewBuildState],
    "analysis_substep": [member.value for member in AnalysisSubstepName],
    # Migration 0016: annotation highlight colors.
    "annotation_color": [member.value for member in AnnotationColor],
    # Migration 0026 (sprint 7 chat).
    "chat_scope": [member.value for member in ChatScope],
    "chat_turn_status": [member.value for member in TurnStatus],
    "chat_proposal_status": [member.value for member in ProposalStatus],
    "chat_proposal_mode": [member.value for member in ProposalMode],
}
