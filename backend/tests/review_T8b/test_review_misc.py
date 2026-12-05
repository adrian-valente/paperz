"""Adversarial review tests for T8b: SSE hub hygiene, upload size mapping, ILIKE escaping,
PATCH error mapping. API-level tests reuse the ``test_api_support`` fixtures."""

import asyncio
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message, Scope

from paperz.api.events import EventHub
from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem, StepTiming
from paperz.queue.enqueue import PgEnqueuer
from paperz.schemas.papers import PaperListResponse
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")

PDF_BYTES = b"%PDF-1.4\n" + b"x" * 11_000


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    paper = Paper(**kwargs)
    db.add(paper)
    await db.flush()
    return paper


# --------------------------------------------------------------------------- SSE hub
# ---------------------------------------------------------------------------


def _sse_scope() -> Scope:
    from typing import cast

    return cast(
        Scope,
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/events",
            "raw_path": b"/api/v1/events",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"test")],
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
        },
    )


async def _drive_until_first_frame(
    app: FastAPI, timeout_s: float = 10.0
) -> tuple[asyncio.Task[None], asyncio.Event, list[Message]]:
    messages: list[Message] = []
    request_sent = False
    disconnect = asyncio.Event()

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        messages.append(message)

    task = asyncio.create_task(app(_sse_scope(), receive, send))
    return task, disconnect, messages


async def test_sse_client_disconnect_unsubscribes_from_hub(
    api_app: FastAPI, authed: None, committed_db: CommittedDB
) -> None:
    """A client that disconnects must not leak its subscriber queue in the hub."""
    hub: EventHub = api_app.state.event_hub
    await hub.wait_ready(timeout_s=10)
    task, disconnect, messages = await _drive_until_first_frame(api_app)
    try:
        deadline = asyncio.get_running_loop().time() + 10
        while (
            not any(m["type"] == "http.response.body" and m.get("body") for m in messages)
            and asyncio.get_running_loop().time() < deadline
        ):
            # publish one event so a frame arrives
            paper = await committed_db.new_paper(**paper_kwargs("unsub"))
            sm = committed_db.sm
            async with sm() as session, session.begin():
                await PgEnqueuer(session)(
                    paper_id=paper.id,
                    kind=QueueItemKind.PROCESS,
                    priority=10,
                    depth=0,
                    exploration_run_id=None,
                    enqueued_by=None,
                )
            await asyncio.sleep(0.05)
        assert hub._subscribers, "the streaming client should be subscribed"
        subscriber_count = len(hub._subscribers)
        assert subscriber_count == 1
    finally:
        disconnect.set()
        await asyncio.wait_for(task, timeout=5)
    # sse-starlette acloses the body iterator on disconnect -> the finally unsubscribes
    assert hub._subscribers == set(), f"leaked subscriber queues: {hub._subscribers}"


# --------------------------------------------------------------------------- upload size cap
# ---------------------------------------------------------------------------


async def test_upload_oversize_pdf_is_422_not_500(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A PDF above the cap maps to 422 (InvalidPdfError), not a 500 — with the cap shrunk so the
    test does not need 100 MB. (The route still reads the whole body into memory first; see the
    review notes.)"""
    monkeypatch.setattr("paperz.pipeline.pdf_fetch.MAX_PDF_BYTES", 1024)
    paper = await _paper(db, title="big")
    big = b"%PDF-1.4\n" + b"x" * 2048
    response = await client.post(
        f"/api/v1/papers/{paper.id}/pdf", files={"file": ("big.pdf", big, "application/pdf")}
    )
    assert response.status_code == 422, response.text
    # nothing attached, nothing enqueued
    assert (
        await db.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
    ).scalars().all() == []


# --------------------------------------------------------------------------- ILIKE escaping
# ---------------------------------------------------------------------------


async def test_search_underscore_and_backslash_are_literal(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    underscore = await _paper(db, title="a_b special")
    plain = await _paper(db, title="axb ordinary")
    backslash = await _paper(db, title="back\\slash title")
    # R4: the Library lists resolved papers only — mark the three as resolved.
    for paper in (underscore, plain, backslash):
        db.add(StepTiming(paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
    await db.flush()

    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "a_b"})).json()
    )
    assert {i.id for i in body.items} == {underscore.id}, "underscore must not act as a wildcard"

    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "back\\slash"})).json()
    )
    assert {i.id for i in body.items} == {backslash.id}, "backslash must be escaped, not error"

    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "_"})).json()
    )
    assert plain.id not in {i.id for i in body.items}


# --------------------------------------------------------------------------- PATCH error mapping
# ---------------------------------------------------------------------------


async def test_patch_retry_conflict_when_paper_has_open_item_is_409(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, title="conflicted", status=PaperStatus.FAILED)
    failed = QueueItem(
        paper_id=paper.id, state=QueueItemState.FAILED, priority=40, depth=1, attempts=3
    )
    db.add(failed)
    db.add(QueueItem(paper_id=paper.id, state=QueueItemState.QUEUED, priority=10, depth=1))
    await db.flush()
    response = await client.patch(f"/api/v1/queue/items/{failed.id}", json={})
    assert response.status_code == 409, response.text


async def test_patch_both_fields_prefers_drop(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, title="both")
    item = QueueItem(paper_id=paper.id, state=QueueItemState.QUEUED, priority=10, depth=0)
    db.add(item)
    await db.flush()
    response = await client.patch(
        f"/api/v1/queue/items/{item.id}", json={"priority": 999, "state": "cancelled"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "cancelled"


# ------------------------------------------------------------- citations: in-direction
# ---------------------------------------------------------------------------


async def test_citations_in_from_queued_citer_is_stub(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """direction=in on a ready paper cited by a still-queued stub: the edge kind reflects the
    *cited* side (library); the citing side is rendered as the (stub) library row."""
    from paperz.models.papers import Citation

    ready = await _paper(db, title="ready", status=PaperStatus.READY)
    stub = await _paper(db, title="stub citer", status=PaperStatus.QUEUED)
    db.add(Citation(citing_id=stub.id, cited_id=ready.id, sources=["s2"]))
    await db.flush()
    response = await client.get(f"/api/v1/papers/{ready.id}/citations", params={"direction": "in"})
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1
    edge = body["items"][0]
    assert edge["citing"]["id"] == str(stub.id)
    assert edge["cited"]["id"] == str(ready.id)
    assert edge["kind"] == "library"


async def test_exploration_run_resume_after_cancel_is_rejected_or_documented(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """What happens when a cancelled run is resumed? The route must not 500."""
    seed = await _paper(db, title="seed", is_seed=True)
    from paperz.models.queue import ExplorationRun

    run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state="cancelled")
    db.add(run)
    await db.flush()
    response = await client.post(f"/api/v1/exploration-runs/{run.id}/resume")
    assert response.status_code in (200, 409), response.text
    if response.status_code == 200:
        # if resurrecting is allowed, it must at least be a sane state
        assert response.json()["state"] in ("active", "paused", "cancelled", "done")
