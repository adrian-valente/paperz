"""Shared domain enums (design §4-§6). T1 maps these onto Postgres enums; every other task
imports them from here instead of redefining string literals."""

from enum import StrEnum


class PaperStatus(StrEnum):
    """Lifecycle of a paper (design §5)."""

    QUEUED = "queued"
    RESOLVING = "resolving"
    PDF_SEARCH = "pdf_search"
    NEEDS_PDF = "needs_pdf"
    PARSING = "parsing"
    ANALYZING = "analyzing"
    EXPLORING = "exploring"
    READY = "ready"
    FAILED = "failed"


class PdfStatus(StrEnum):
    UNKNOWN = "unknown"
    SEARCHING = "searching"
    FOUND = "found"
    NOT_FOUND = "not_found"
    UPLOADED = "uploaded"


class QueueItemState(StrEnum):
    """State of a ``queue_items`` row (design §6.7)."""

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARKED = "parked"

    @property
    def is_terminal(self) -> bool:
        return self in {QueueItemState.DONE, QueueItemState.FAILED, QueueItemState.CANCELLED}


class QueueItemKind(StrEnum):
    PROCESS = "process"
    REPROCESS = "reprocess"
    RESUME_AFTER_PDF = "resume_after_pdf"


class ExplorationRunState(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    DONE = "done"


class ArtifactKind(StrEnum):
    LANDING_URL = "landing_url"
    PDF = "pdf"
    DATASET = "dataset"
    CODE = "code"
    SUPPLEMENTARY = "supplementary"
    OTHER = "other"


class SourceName(StrEnum):
    """Where a piece of data came from. Used for ``papers.field_sources``, ``artifacts.source``
    and ``citations.sources`` (design §4, §13.1)."""

    S2 = "s2"
    CROSSREF = "crossref"
    ARXIV = "arxiv"
    BIORXIV = "biorxiv"
    PUBMED = "pubmed"
    UNPAYWALL = "unpaywall"
    UPLOAD = "upload"
    EXTENSION = "extension"
    REGEX_EXTRACTED = "regex_extracted"
    LLM_EXTRACTED = "llm_extracted"
    HUMAN = "human"


class UserRole(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


class SettingKey(StrEnum):
    """Keys of the runtime ``settings`` table (seeded by T1)."""

    EXPLORATION_MAX_DEPTH = "exploration.max_depth"
    QUEUE_CONCURRENCY = "queue.concurrency"
