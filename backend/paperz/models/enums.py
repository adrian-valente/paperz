"""Native Postgres enum types used by the schema (T1 sprint-1 types, T14 sprint-2 types, T29
sprint-3 label/review types).

The values are imported from the frozen contracts (``paperz.contracts.domain``,
``paperz.contracts.pipeline.StepName``, ``paperz.contracts.sources.IdKind``,
``paperz.contracts.analysis.AnalysisSubstepName``, ``paperz.contracts.labels``) and are never
duplicated as string literals: migration ``0002`` builds the ``CREATE TYPE`` statements from the
same enums, so model, migration and contract can never drift apart. ``ReadStatus`` is the one
enum the contracts do not define (design §4.6 ``user_paper_state.read_status``); it lives here
next to the others.

The sprint-2 types (``section_kind``, ``classification_source``, ``llm_task``, design §4.2-§4.4)
were added to ``PG_ENUMS`` by T14: migration 0002 creates them on fresh databases (it reads this
module at run time), and migration ``0007`` creates them only when missing (a guarded ``DO``
block, because PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``) for databases that were migrated
before T14 (e.g. the live instance), so the upgrade path works everywhere.

The sprint-3 types (``label_created_by``, ``paper_label_source``, ``review_author``,
``review_trigger``, ``review_build_mode``, ``review_build_state`` from
``paperz.contracts.labels``, and ``analysis_substep`` from ``paperz.contracts.analysis``, design
§4.5/§6.5c/§6.8) were added to ``PG_ENUMS`` by T29 the same way: migration 0002 creates them on
fresh databases, and migration ``0012`` re-creates them only when missing (guarded ``DO`` block)
for databases migrated before T29. ``llm_task`` and ``setting_key`` additionally gain the
sprint-3 *values* in 0012 via ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` (autocommit block), for
databases whose types were created before T28 extended the contracts.

The sprint-4 type (``annotation_color`` from ``paperz.contracts.annotations``, design §4.6/§9.3)
was added to ``PG_ENUMS`` by T40 the same way: migration 0002 creates it on fresh databases, and
migration ``0016`` re-creates it only when missing (guarded ``DO`` block) for databases migrated
before T40 (e.g. the live instance).
"""

from enum import StrEnum

import sqlalchemy as sa

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    ExplorationRunState,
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
exploration_run_state = pg_enum(ExplorationRunState, "exploration_run_state")
artifact_kind = pg_enum(ArtifactKind, "artifact_kind")
source_name = pg_enum(SourceName, "source_name")
user_role = pg_enum(UserRole, "user_role")
setting_key = pg_enum(SettingKey, "setting_key")
step_name = pg_enum(StepName, "step_name")
id_kind = pg_enum(IdKind, "id_kind")
read_status = pg_enum(ReadStatus, "read_status")

# Sprint 2 (T14, design §4.2-§4.4): parsing and analysis.
section_kind = pg_enum(SectionKind, "section_kind")
classification_source = pg_enum(ClassificationSource, "classification_source")
llm_task = pg_enum(LlmTask, "llm_task")

# Sprint 3 (T29, design §4.5, §6.5c, §6.8; planning/2026-11-30-sprint-3.md): labels and review
# pages, plus the analysis sub-step enum used by ``queue_items.analysis_substeps``.
label_created_by = pg_enum(LabelCreatedBy, "label_created_by")
paper_label_source = pg_enum(PaperLabelSource, "paper_label_source")
review_author = pg_enum(ReviewAuthor, "review_author")
review_trigger = pg_enum(ReviewTrigger, "review_trigger")
review_build_mode = pg_enum(ReviewBuildMode, "review_build_mode")
review_build_state = pg_enum(ReviewBuildState, "review_build_state")
analysis_substep = pg_enum(AnalysisSubstepName, "analysis_substep")

# Sprint 4 (T40, design §4.6/§9.3; planning/2026-12-04-sprint-4.md): the annotation highlight
# palette. 0002 creates the type on fresh databases; 0016 re-creates it when missing.
annotation_color = pg_enum(AnnotationColor, "annotation_color")

#: All PG enum types of the schema, name -> allowed values (in contract order).
#: Migration 0002 creates exactly these types on a fresh database; migrations 0007 and 0012
#: re-create the ones added after them when missing (guarded ``DO`` block) for databases
#: migrated before the corresponding task, and 0012 adds the sprint-3 ``llm_task`` /
#: ``setting_key`` values with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS``.
PG_ENUMS: dict[str, list[str]] = {
    "paper_status": [member.value for member in PaperStatus],
    "pdf_status": [member.value for member in PdfStatus],
    "queue_item_state": [member.value for member in QueueItemState],
    "queue_item_kind": [member.value for member in QueueItemKind],
    "exploration_run_state": [member.value for member in ExplorationRunState],
    "artifact_kind": [member.value for member in ArtifactKind],
    "source_name": [member.value for member in SourceName],
    "user_role": [member.value for member in UserRole],
    "setting_key": [member.value for member in SettingKey],
    "step_name": [member.value for member in StepName],
    "id_kind": [member.value for member in IdKind],
    "read_status": [member.value for member in ReadStatus],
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
    # sprint 4 (0016, T40): annotation highlight colors.
    "annotation_color": [member.value for member in AnnotationColor],
}
