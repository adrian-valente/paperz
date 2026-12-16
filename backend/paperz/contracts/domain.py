"""Shared domain enums (design §4-§6). ``paperz.models.enums`` maps them onto Postgres enums;
all other code imports them from here instead of redefining string literals."""

from enum import StrEnum


class PaperStatus(StrEnum):
    """Lifecycle of a paper (design §5, sprint 6: the library model).

    ``unprocessed`` is a reference that was never processed — the default for papers created
    from reference lists. Only papers the user added to the library are ever processed, so a
    ``queued`` status always means "a library paper waiting for its queue item".
    """

    UNPROCESSED = "unprocessed"
    QUEUED = "queued"
    RESOLVING = "resolving"
    PDF_SEARCH = "pdf_search"
    NEEDS_PDF = "needs_pdf"
    PARSING = "parsing"
    ANALYZING = "analyzing"
    FETCHING_REFERENCES = "fetching_references"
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
    DATACITE = "datacite"
    UPLOAD = "upload"
    EXTENSION = "extension"
    REGEX_EXTRACTED = "regex_extracted"
    LLM_EXTRACTED = "llm_extracted"
    HUMAN = "human"
    LANDING_PAGE = "landing_page"


class UserRole(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


class SettingKey(StrEnum):
    """Keys of the runtime ``settings`` table (default values seeded by the migrations).

    ``EXPLORATION_MAX_DEPTH`` is **legacy**: merged migration 0002 still seeds the row from this
    member on fresh databases, so it must stay importable; migration 0020 deletes the row and
    nothing reads the key anymore (sprint 6 removed the setting with exploration).
    """

    # Legacy (see the class docstring): kept only so migration 0002 can seed it; 0020 deletes it.
    EXPLORATION_MAX_DEPTH = "exploration.max_depth"
    QUEUE_CONCURRENCY = "queue.concurrency"
    LLM_MODELS = "llm.models"
    """``{LlmTask value: LiteLLM model id}``, e.g. ``{"summarize": "mistral/mistral-large-4"}``."""
    LLM_MAX_PARALLEL = "llm.max_parallel"
    """Parallel LLM calls within one paper (design §12), default 4."""
    LLM_REQUESTS_PER_S = "llm.requests_per_s"
    """Provider request rate shared by all processes (Mistral tiers differ)."""
    LLM_PRICES = "llm.prices"
    """Optional ``{model: {"input_per_mtok": float, "output_per_mtok": float}}`` overrides for
    models missing from LiteLLM's price table."""
    # Seeded by migration 0012; shapes in :mod:`paperz.contracts.labels`.
    REVIEWS_SCHEDULE = "reviews.schedule"
    """:class:`~paperz.contracts.labels.ReviewSchedule`: nightly review build hour/timezone."""
    LABELS_DEDUP = "labels.dedup"
    """:class:`~paperz.contracts.labels.LabelDedupThresholds`: new-label dedup thresholds."""
    LABELS_TOP_K = "labels.top_k"
    """Vocabularies larger than this send only the top-K candidates by embedding similarity, plus
    the whole-word text matches and the top-K most used labels (follow-up 2026-12-14)."""
    LABELS_LABELLING = "labels.labelling"
    """:class:`~paperz.contracts.labels.LabellingSettings`: the shared labelling configuration of
    the one label vocabulary (seeded by migration 0022)."""
    # Seeded by migration 0017; shape in :mod:`paperz.contracts.sources`.
    PDF_RESEARCH = "pdf.research"
    """:class:`~paperz.contracts.sources.PdfResearchSchedule`: optional periodic open-access PDF
    re-search for needs_pdf papers (off by default)."""


# --- Parsing and analysis (design §4.2-§4.4, §6.4-§6.5) -------------------------------------


class SectionKind(StrEnum):
    """Kind of a parsed section (design §4.2, extended with conclusion/code availability)."""

    ABSTRACT = "abstract"
    INTRO = "intro"
    METHODS = "methods"
    RESULTS = "results"
    DISCUSSION = "discussion"
    CONCLUSION = "conclusion"
    DATA_AVAILABILITY = "data_availability"
    CODE_AVAILABILITY = "code_availability"
    OTHER = "other"


class ClassificationSource(StrEnum):
    """Who produced a classification. Human rows are never overwritten by reprocessing; the LLM
    row is still stored next to them so the UI can show the suggestion (design §3)."""

    LLM = "llm"
    HUMAN = "human"


class LlmTask(StrEnum):
    """LLM tasks (design §12). Keys of ``SettingKey.LLM_MODELS``, ``prompt_templates.task`` and
    ``llm_usage.task``."""

    CLASSIFY_TYPE = "classify_type"
    SUMMARIZE = "summarize"
    SUMMARIZE_SECTION_NOTES = "summarize_section_notes"
    CLASSIFY_CITATIONS = "classify_citations"
    EXTRACT_ARTIFACTS = "extract_artifacts"
    EMBED = "embed"
    # Labels and review pages (design §6.5c, §6.8).
    LABEL_PAPER = "label_paper"
    """Assign a paper labels from the library-wide vocabulary and propose new labels."""
    LABEL_DEDUP = "label_dedup"
    """Decide whether a proposed label is the same as an existing one (0.80-0.92 similarity)."""
    REVIEW_UPDATE = "review_update"
    """Incremental update of a label's review page with newly labelled papers."""
    REVIEW_NOTES = "review_notes"
    """Full rebuild, map step: notes on one cluster of a label's papers."""
    REVIEW_REBUILD = "review_rebuild"
    """Full rebuild, reduce step: compose the page from the cluster notes."""
    # The LLM check of ambiguous references (analysis sub-step ``check_references``, one batched
    # call per paper).
    CHECK_REFERENCES = "check_references"
    """Decide the ambiguous reference items of one paper (same work / different work / not a
    reference); the deterministic layer already handled the clear cases."""
    # Chat with a paper or the library (sprint 7): one model call per harness step, streamed,
    # with tool calls (``paperz.contracts.llm.ChatLlmClient.stream_chat``).
    CHAT = "chat"
    """One step of a chat turn: the model answers or asks for library tools."""
