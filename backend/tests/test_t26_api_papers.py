"""T26 tests: ``GET /papers`` hides the *unexplored* stubs by default and returns them with
``show_unexplored=true`` — papers beyond the current ``exploration.max_depth`` that have never
been processed (no queue item, status ``queued``), i.e. the ``unexplored`` bucket of the
exploration-run counts. The library's "Show unexplored references" toggle sends the parameter.

Marked ``db`` (the API app needs the migrated test database); fixtures come from
``test_api_support`` like the other API tests.
"""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemState
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.schemas.papers import PaperListResponse
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


async def _paper(db: AsyncSession, title: str, *, min_depth: int, status: PaperStatus) -> Paper:
    paper = Paper(title=title, min_depth=min_depth, status=status, is_seed=min_depth == 0)
    db.add(paper)
    await db.flush()
    return paper


async def test_list_papers_hides_unexplored_stubs_by_default(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seed = await _paper(db, "Seed paper", min_depth=0, status=PaperStatus.READY)
    within = await _paper(db, "Depth-1 reference", min_depth=1, status=PaperStatus.QUEUED)
    # Beyond max depth (1), never processed: hidden by default.
    unexplored = await _paper(db, "Beyond-depth stub", min_depth=5, status=PaperStatus.QUEUED)
    # Beyond max depth but with a queue item (e.g. the depth was lowered after enqueue):
    # still pending work, stays visible.
    beyond_with_item = await _paper(
        db, "Beyond-depth queued", min_depth=5, status=PaperStatus.QUEUED
    )
    db.add(QueueItem(paper_id=beyond_with_item.id, state=QueueItemState.QUEUED))
    # Beyond max depth but already processed (ready): visible.
    beyond_ready = await _paper(db, "Beyond-depth ready", min_depth=5, status=PaperStatus.READY)
    await db.flush()

    # (Assert on membership, not equality: other db tests may have committed rows.)
    body = PaperListResponse.model_validate((await client.get("/api/v1/papers")).json())
    ids = {item.id for item in body.items}
    assert {seed.id, within.id, beyond_with_item.id, beyond_ready.id} <= ids
    assert unexplored.id not in ids

    shown = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"show_unexplored": "true"})).json()
    )
    assert unexplored.id in {item.id for item in shown.items}


async def test_list_papers_unexplored_filter_composes_with_the_others(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _paper(db, "Alpha seed", min_depth=0, status=PaperStatus.READY)
    unexplored = await _paper(db, "Zzq beyond-depth stub", min_depth=9, status=PaperStatus.QUEUED)
    await db.flush()

    # A title search still hides the unexplored stub by default ...
    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "Zzq"})).json()
    )
    assert body.items == []
    # ... and show_unexplored brings it back together with the search.
    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "Zzq", "show_unexplored": "true"})).json()
    )
    assert [item.id for item in body.items] == [unexplored.id]
