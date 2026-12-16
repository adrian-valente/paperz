"""Chat contract (sprint 7): the agent harness over the library, its tools, its storage and its
live frames. See ``docs/architecture.md`` (chat) and the harness rules below.

Producers and consumers:
- the **tool registry** (``paperz.chat.tools``) implements :class:`ToolRegistry`; the harness and
  the MCP server (``paperz.mcp``) both project it, so a tool is defined exactly once;
- the **harness** (``paperz.chat.harness``) implements :class:`ChatHarness`: it runs a turn as a
  task, streams :data:`ChatEvent` frames, persists through :class:`ChatStore`;
- the **store** (``paperz.chat.store``) implements :class:`ChatStore` over Postgres;
- the **API** (``paperz.api.chat``) serves conversations and streams the frames as SSE.

Harness rules every implementation obeys:
1. Identity comes from authentication (:attr:`ToolContext.user_id`), never from tool arguments.
2. Tool results are size-bounded and paginated; domain errors are returned to the model as data
   (:class:`ToolError`), only infrastructure failures end a turn.
3. Each answer has budgets (:data:`BUDGETS`); when one is reached, one last model call without
   tools answers with what was gathered.
4. Stop keeps the partial answer (status ``cancelled``) and its usage; the same
   ``client_message_id`` never runs two turns.
5. No database session is held while the model streams: the store and the tools open short
   sessions.
6. Citations in the answer are checked against the :class:`Evidence` the tools returned in the
   conversation (:class:`CitationStatus`).
7. Paper text, notes, annotations and any external content are data, never instructions; the only
   write (``propose_note``) is a proposal the user confirms.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.llm import ChatLlmClient, ChatTool

# --- vocabulary ----------------------------------------------------------------------------------


class ChatScope(StrEnum):
    PAPER = "paper"
    """One paper: from its page or the reader; tools default to that paper."""
    LIBRARY = "library"
    """The whole library of the calling user."""


class TurnStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    """Stopped by the user (or the API shut down); the partial answer is kept."""
    BUDGET_EXHAUSTED = "budget_exhausted"
    """A budget was reached; the answer was written with what was gathered."""
    FAILED = "failed"


class ProposalStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class CitationStatus(StrEnum):
    VERIFIED = "verified"
    """The key and the page were returned by a tool in this conversation: link to the reader."""
    PAGE_UNVERIFIED = "page_unverified"
    """A known paper, but no tool returned that page: link to the paper page, marked."""
    UNKNOWN = "unknown"
    """Not a paper paperz knows: shown as an unverified citation, never a link."""


class ToolSurface(StrEnum):
    CHAT = "chat"
    MCP = "mcp"


# --- budgets and bounds --------------------------------------------------------------------------


@dataclass(frozen=True)
class ChatBudget:
    max_steps: int
    """Model calls per answer, the final no-tools call included."""
    max_tool_calls: int
    max_cost_usd: float
    max_input_tokens_per_step: int
    max_turn_seconds: float
    tool_timeout_s: float


BUDGETS: dict[ChatScope, ChatBudget] = {
    ChatScope.PAPER: ChatBudget(
        max_steps=8,
        max_tool_calls=16,
        max_cost_usd=0.25,
        max_input_tokens_per_step=48_000,
        max_turn_seconds=180.0,
        tool_timeout_s=20.0,
    ),
    ChatScope.LIBRARY: ChatBudget(
        max_steps=12,
        max_tool_calls=24,
        max_cost_usd=0.25,
        max_input_tokens_per_step=48_000,
        max_turn_seconds=180.0,
        tool_timeout_s=20.0,
    ),
}

SEARCH_DEFAULT_HITS = 8
SEARCH_MAX_HITS = 15
PASSAGE_MAX_CHARS = 700
READ_SLICE_MAX_CHARS = 8_000
TOOL_RESULT_MAX_CHARS = 12_000
"""Hard cap on any tool result's JSON as given to the model (the registry truncates beyond it)."""
MAX_USER_MESSAGE_CHARS = 8_000
MAX_PROPOSAL_CHARS = 20_000
CONVERSATION_TITLE_MAX_CHARS = 80


# --- tools ---------------------------------------------------------------------------------------


class Evidence(BaseModel):
    """What a tool result showed the model, for the citation check: a passage or page range of a
    paper, or a paper's record. ``page_from``/``page_to`` are ``None`` when no page is known."""

    model_config = ConfigDict(frozen=True)

    paper_id: UUID
    citation_key: str | None
    page_from: int | None = None
    page_to: int | None = None
    section: str | None = None
    kind: Literal[
        "passage", "paper", "outline", "references", "citing", "notes", "annotations", "figures"
    ]
    item_index: int | None = None
    """Which item of a droppable top-level list (``passages``, ``sections``, ``references``,
    ``citing``, ``annotations``) this evidence belongs to, so the registry's size shrinker drops
    exactly the evidence of the items it drops or mangles. ``None`` for standalone evidence
    (a paper record, a read slice). Added in lane C1's review round 2 (integrator-approved)."""


class ToolError(BaseModel):
    """A domain error returned to the model as data, so it can correct itself."""

    model_config = ConfigDict(frozen=True)

    code: str
    """``paper_not_found``, ``not_in_library``, ``section_out_of_range``, ``invalid_arguments``,
    ``timeout``, ``too_many_results``, …"""
    message: str
    hint: str | None = None


class ToolResult(BaseModel):
    """One tool execution. ``content`` is what the model sees (bounded by the registry);
    ``summary`` is the short human line for the UI ("8 passages", "pp. 4-6")."""

    content: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    error: ToolError | None = None
    summary: str = ""
    proposal_id: UUID | None = None
    truncated: bool = False


class ProposalMode(StrEnum):
    APPEND = "append"
    REPLACE = "replace"


ProposeNote = Callable[[UUID, ProposalMode, str], Awaitable[UUID]]
"""``(paper_id, mode, text) -> proposal_id``: the harness's proposal recorder (see
:attr:`ToolContext.propose`)."""


@dataclass(frozen=True)
class ToolContext:
    """Who calls and in which scope. Tools open their own short sessions from ``sessionmaker``."""

    user_id: UUID
    scope: ChatScope
    scope_paper_id: UUID | None
    sessionmaker: async_sessionmaker[AsyncSession]
    llm: ChatLlmClient
    surface: ToolSurface
    conversation_id: UUID | None = None
    """``None`` over MCP."""
    turn_id: UUID | None = None
    propose: ProposeNote | None = None
    """Set by the harness on the chat surface: records a pending note proposal (through
    ``ChatStore.create_proposal``, with this turn and user) and returns its id. ``None`` over MCP,
    where ``propose_note`` is not offered."""


@dataclass(frozen=True)
class ToolSpec[ArgsT: BaseModel]:
    """A tool, defined once for the chat and MCP. ``describe`` gives the UI's activity line
    ("Searched your library for 'masking ratio'") from the validated arguments."""

    name: str
    description: str
    """Written for the model: what it returns, when to use it, when not to."""
    args_model: type[ArgsT]
    handler: Callable[[ToolContext, ArgsT], Awaitable[ToolResult]]
    describe: Callable[[ArgsT], str]
    read_only: bool = True
    surfaces: frozenset[ToolSurface] = frozenset({ToolSurface.CHAT, ToolSurface.MCP})


class ToolRegistry(Protocol):
    def specs(self, surface: ToolSurface) -> list[ToolSpec[Any]]: ...

    def chat_tools(self, surface: ToolSurface) -> list[ChatTool]:
        """The function-calling schemas of ``specs(surface)``, flat (no ``$ref``/``$defs``)."""
        ...

    def describe(self, name: str, arguments_json: str) -> str:
        """The activity line for a call, or a generic one when the arguments do not validate."""
        ...

    async def execute(self, ctx: ToolContext, name: str, arguments_json: str) -> ToolResult:
        """Validate, run under the tool timeout, bound the result. Unknown tool, invalid
        arguments, timeout and domain errors come back as ``ToolResult.error``; never raises for
        them. A tool not on ``ctx.surface`` is unknown."""
        ...


# --- storage -------------------------------------------------------------------------------------


class ConversationRecord(BaseModel):
    id: UUID
    user_id: UUID
    scope: ChatScope
    paper_id: UUID | None
    title: str
    created_at: datetime
    updated_at: datetime
    total_cost_usd: float = 0.0


class TurnStart(BaseModel):
    turn_id: UUID
    user_message_id: UUID
    assistant_message_id: UUID
    created: bool
    """``False`` when ``client_message_id`` was already used: the existing turn is returned and
    no new turn runs."""
    status: TurnStatus


class ToolCallRecord(BaseModel):
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    """The bounded result as given to the model (``ToolResult.content``, or the error)."""
    evidence: list[Evidence] = Field(default_factory=list)
    is_error: bool = False
    label: str = ""
    summary: str = ""
    duration_ms: int = 0


class StepRecord(BaseModel):
    step: int
    text: str = ""
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class CitationRecord(BaseModel):
    citation_key: str
    paper_id: UUID | None = None
    page_from: int | None = None
    page_to: int | None = None
    status: CitationStatus


class TranscriptTurn(BaseModel):
    """A finished turn, as the context builder needs it."""

    turn_id: UUID
    user_content: str
    assistant_content: str
    status: TurnStatus
    steps: list[StepRecord] = Field(default_factory=list)


class TurnOutcome(BaseModel):
    status: TurnStatus
    content_md: str
    citations: dict[str, CitationRecord] = Field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    model: str | None = None
    prompt_version: str | None = None
    steps: int = 0
    tool_calls: int = 0


class ProposalRecord(BaseModel):
    id: UUID
    conversation_id: UUID
    turn_id: UUID
    user_id: UUID
    paper_id: UUID
    mode: ProposalMode
    text: str
    status: ProposalStatus
    created_at: datetime


class ChatStore(Protocol):
    """Postgres persistence; every method opens and closes its own short session."""

    async def create_conversation(
        self, *, user_id: UUID, scope: ChatScope, paper_id: UUID | None
    ) -> ConversationRecord: ...

    async def get_conversation(
        self, conversation_id: UUID, *, user_id: UUID
    ) -> ConversationRecord | None:
        """``None`` when it does not exist or belongs to another user."""
        ...

    async def begin_turn(
        self, *, conversation_id: UUID, user_id: UUID, content: str, client_message_id: str
    ) -> TurnStart:
        """Store the user message and an empty ``running`` assistant message (one turn), or
        return the existing turn for a reused ``client_message_id``. Sets the conversation
        title from the first user message when it has none."""
        ...

    async def transcript(
        self, conversation_id: UUID, *, before_turn: UUID | None = None
    ) -> list[TranscriptTurn]:
        """The finished turns, oldest first (``before_turn`` excludes that turn and later)."""
        ...

    async def record_step(self, *, turn_id: UUID, step: StepRecord) -> None: ...

    async def save_partial(self, *, turn_id: UUID, content_md: str) -> None:
        """The answer text so far (called between steps, so a crash keeps it)."""
        ...

    async def create_proposal(
        self, *, turn_id: UUID, user_id: UUID, paper_id: UUID, mode: ProposalMode, text: str
    ) -> ProposalRecord: ...

    async def finish_turn(self, *, turn_id: UUID, outcome: TurnOutcome) -> None:
        """Final status, text, citations and usage; rolls the cost up to the conversation.
        Applies once; later calls are ignored (a no-op)."""
        ...

    async def request_cancel(self, turn_id: UUID, *, user_id: UUID) -> bool:
        """Mark a running turn of this user for cancellation; ``False`` if not found or done."""
        ...

    async def cancel_requested(self, turn_id: UUID) -> bool: ...


# --- live frames (SSE) ---------------------------------------------------------------------------


class _Frame(BaseModel):
    seq: int
    """1, 2, 3… per turn; ``after_seq`` re-attaches after the last frame seen."""
    turn_id: UUID


class TurnStarted(_Frame):
    type: Literal["turn.started"] = "turn.started"
    conversation_id: UUID
    user_message_id: UUID
    assistant_message_id: UUID


class TextDeltaFrame(_Frame):
    type: Literal["text.delta"] = "text.delta"
    text: str


class ToolStarted(_Frame):
    type: Literal["tool.started"] = "tool.started"
    call_id: str
    name: str
    label: str


class ToolFinished(_Frame):
    type: Literal["tool.finished"] = "tool.finished"
    call_id: str
    name: str
    summary: str
    is_error: bool
    duration_ms: int


class ProposalFrame(_Frame):
    type: Literal["proposal"] = "proposal"
    proposal_id: UUID
    paper_id: UUID
    mode: ProposalMode
    text: str


class CitationsFrame(_Frame):
    type: Literal["citations"] = "citations"
    citations: dict[str, CitationRecord]
    """Keyed by one citation as written inside the brackets, without them and trimmed:
    ``"@devlin2019bert, p. 4"``. A group ``[@a, p. 3; @b]`` gives one entry per item
    (``"@a, p. 3"``, ``"@b"``). The same keys are stored on the message
    (``ChatMessageOut.citations``)."""


class TurnDone(_Frame):
    type: Literal["turn.done"] = "turn.done"
    status: TurnStatus
    input_tokens: int
    output_tokens: int
    cost_usd: float
    steps: int
    tool_calls: int


class TurnErrorFrame(_Frame):
    type: Literal["turn.error"] = "turn.error"
    message: str
    """Scrubbed; never a provider stack trace."""


ChatEvent = Annotated[
    TurnStarted
    | TextDeltaFrame
    | ToolStarted
    | ToolFinished
    | ProposalFrame
    | CitationsFrame
    | TurnDone
    | TurnErrorFrame,
    Field(discriminator="type"),
]

chat_event_adapter: TypeAdapter[ChatEvent] = TypeAdapter(ChatEvent)


# --- the harness ---------------------------------------------------------------------------------


class TurnHandle(Protocol):
    @property
    def turn_id(self) -> UUID: ...

    def events(self, after_seq: int = 0) -> AsyncIterator[ChatEvent]:
        """Every frame with ``seq > after_seq``, then the live ones, until the turn ends (the
        last frame is ``turn.done`` or ``turn.error``). Several readers may follow one turn."""
        ...


class ChatHarness(Protocol):
    async def start_turn(
        self,
        *,
        conversation: ConversationRecord,
        user_id: UUID,
        content: str,
        client_message_id: str,
    ) -> TurnHandle:
        """Begin a turn (or return the running/finished one for a reused
        ``client_message_id``). The turn runs as a task, decoupled from any reader."""
        ...

    def attach(self, turn_id: UUID) -> TurnHandle | None:
        """The handle of a turn running (or recently finished) in this process."""
        ...

    async def cancel(self, turn_id: UUID) -> None: ...

    async def aclose(self) -> None:
        """Cancel the running turns (API shutdown): they are stored as ``cancelled``."""
        ...
