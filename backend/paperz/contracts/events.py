"""Live events (design §9.4). Published by T6 (and T3 for circuit breakers) through Postgres
``NOTIFY paperz_events``; bridged to SSE by T8a/T8b; consumed by the frontend (T9-T11).

Postgres limits NOTIFY payloads to 8000 bytes, so events carry ids and states, never full
objects: clients re-fetch what they display.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    QueueItemState,
    SourceName,
)

EVENTS_CHANNEL = "paperz_events"
MAX_PAYLOAD_BYTES = 7900


class QueueItemChanged(BaseModel):
    type: Literal["queue.item"] = "queue.item"
    item_id: UUID
    paper_id: UUID
    state: QueueItemState
    priority: int
    error: str | None = None


class QueueStepChanged(BaseModel):
    """The running item started a new step (``step`` is a ``StepName`` value)."""

    type: Literal["queue.step"] = "queue.step"
    item_id: UUID
    paper_id: UUID
    step: str
    started_at: datetime


class AnalysisProgress(BaseModel):
    """The running item's ``analyze`` step started a sub-step (``substep`` is an
    ``AnalysisSubstepName`` value) -- sprint 2, published by T21a's orchestrator."""

    type: Literal["analysis.substep"] = "analysis.substep"
    item_id: UUID
    paper_id: UUID
    substep: str


class QueueStateChanged(BaseModel):
    """Global queue paused/resumed or concurrency changed."""

    type: Literal["queue.state"] = "queue.state"
    paused: bool
    concurrency: int
    reason: str | None = None


class PaperStatusChanged(BaseModel):
    type: Literal["paper.status"] = "paper.status"
    paper_id: UUID
    status: PaperStatus


class ExplorationRunChanged(BaseModel):
    type: Literal["exploration_run"] = "exploration_run"
    run_id: UUID
    seed_paper_id: UUID
    state: ExplorationRunState
    counts: dict[str, int]


class SourcePaused(BaseModel):
    """A source's circuit breaker opened (``until`` set) or closed (``until`` is None)."""

    type: Literal["source.paused"] = "source.paused"
    source: SourceName
    until: datetime | None


Event = Annotated[
    QueueItemChanged
    | QueueStepChanged
    | AnalysisProgress
    | QueueStateChanged
    | PaperStatusChanged
    | ExplorationRunChanged
    | SourcePaused,
    Field(discriminator="type"),
]

_adapter: TypeAdapter[Event] = TypeAdapter(Event)


def encode_event(event: Event) -> str:
    payload = event.model_dump_json()
    if len(payload.encode()) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"event payload too large for NOTIFY: {len(payload)} bytes")
    return payload


def decode_event(payload: str | bytes) -> Event:
    return _adapter.validate_json(payload)
