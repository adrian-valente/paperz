"""Native Postgres enum types used by the schema (T1 sprint-1 types, T14 sprint-2 types).

The values are imported from the frozen contracts (``paperz.contracts.domain``,
``paperz.contracts.pipeline.StepName``, ``paperz.contracts.sources.IdKind``) and are never
duplicated as string literals: migration ``0002`` builds the ``CREATE TYPE`` statements from the
same enums, so model, migration and contract can never drift apart. ``ReadStatus`` is the one
enum the contracts do not define (design §4.6 ``user_paper_state.read_status``); it lives here
next to the others.

The sprint-2 types (``section_kind``, ``classification_source``, ``llm_task``, design §4.2-§4.4)
were added to ``PG_ENUMS`` by T14: migration 0002 creates them on fresh databases (it reads this
module at run time), and migration ``0007`` creates them only when missing (a guarded ``DO``
block, because PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``) for databases that were migrated
before T14 (e.g. the live instance), so the upgrade path works everywhere.
"""

from enum import StrEnum

import sqlalchemy as sa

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

#: All PG enum types of the schema, name -> allowed values (in contract order).
#: Migration 0002 creates exactly these types on a fresh database; migration 0007 re-creates the
#: sprint-2 ones when missing (guarded ``DO`` block) for databases migrated before T14.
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
}
