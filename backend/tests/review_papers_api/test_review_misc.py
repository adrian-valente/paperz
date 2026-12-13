"""Edge cases of the papers, queue and events API: SSE hub hygiene (a disconnecting client
unsubscribes), ILIKE escaping in the library search, ``PATCH /queue/items`` error mapping, and
in-direction citations from an unprocessed reference citer. API-level tests reuse the
``test_api_support`` fixtures."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message

from paperz.api.events import EventHub
from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.queue.enqueue import PgEnqueuer
from paperz.schemas.papers import PaperListResponse
from tests.test_api_events import _sse_scope
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    paper = Paper(**kwargs)
    db.add(paper)
    await db.flush()
    return paper


# --------------------------------------------------------------------------- SSE hub
# ---------------------------------------------------------------------------


async def _drive_until_first_frame(
    app: FastAPI,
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


# --------------------------------------------------------------------------- ILIKE escaping
# ---------------------------------------------------------------------------


async def test_search_underscore_and_backslash_are_literal(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    underscore = await _paper(db, title="a_b special", in_library=True)
    plain = await _paper(db, title="axb ordinary", in_library=True)
    backslash = await _paper(db, title="back\\slash title", in_library=True)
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
    failed = QueueItem(paper_id=paper.id, state=QueueItemState.FAILED, priority=40, attempts=3)
    db.add(failed)
    db.add(QueueItem(paper_id=paper.id, state=QueueItemState.QUEUED, priority=10))
    await db.flush()
    response = await client.patch(f"/api/v1/queue/items/{failed.id}", json={})
    assert response.status_code == 409, response.text


async def test_patch_both_fields_prefers_drop(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, title="both")
    item = QueueItem(paper_id=paper.id, state=QueueItemState.QUEUED, priority=10)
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


async def test_citations_in_lists_library_citers_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """direction=in lists **library citers only** (L2): a reference citing the paper is not
    listed; the edge kind reflects the *cited* side (library)."""
    from paperz.models.papers import Citation

    ready = await _paper(db, title="ready", status=PaperStatus.READY, in_library=True)
    library_citer = await _paper(
        db, title="library citer", status=PaperStatus.QUEUED, in_library=True
    )
    stub = await _paper(
        db, title="reference citer", status=PaperStatus.UNPROCESSED, in_library=False
    )
    db.add(Citation(citing_id=library_citer.id, cited_id=ready.id, sources=["s2"]))
    db.add(Citation(citing_id=stub.id, cited_id=ready.id, sources=["s2"]))
    await db.flush()
    response = await client.get(f"/api/v1/papers/{ready.id}/citations", params={"direction": "in"})
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1  # the reference citer is not listed
    edge = body["items"][0]
    assert edge["citing"]["id"] == str(library_citer.id)
    assert edge["cited"]["id"] == str(ready.id)
    assert edge["kind"] == "library"
