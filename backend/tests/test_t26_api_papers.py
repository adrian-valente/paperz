"""T26/R4 tests: ``GET /papers`` lists only **resolved** papers by default (the resolve step
completed at least once — :func:`paperz.search.scope.library_predicate`, follow-up round R4) and
returns the rest with ``show_unexplored=true`` — papers still waiting in the queue (``queued`` /
``resolving``, no resolve ``step_timings`` row) and unexplored reference stubs.

Marked ``db`` (the API app needs the migrated test database); fixtures come from
``test_api_support`` like the other API tests.
"""

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem, StepTiming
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


async def _mark_resolved(db: AsyncSession, paper: Paper) -> None:
    """The resolve step completed once for this paper (a ``step_timings`` row, as the runner
    writes on every step commit)."""
    db.add(StepTiming(id=uuid.uuid4(), paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
    await db.flush()


async def test_list_papers_lists_resolved_papers_only_by_default(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seed = await _paper(db, "Seed paper", min_depth=0, status=PaperStatus.READY)
    await _mark_resolved(db, seed)
    # Within max depth but never processed: hidden by default (R4: not resolved yet).
    unresolved = await _paper(db, "Depth-1 reference", min_depth=1, status=PaperStatus.QUEUED)
    # Beyond max depth, never processed: hidden by default.
    unexplored = await _paper(db, "Beyond-depth stub", min_depth=5, status=PaperStatus.QUEUED)
    # Beyond max depth but with a queue item (e.g. the depth was lowered after enqueue):
    # still waiting for its first resolve, hidden as well.
    beyond_with_item = await _paper(
        db, "Beyond-depth queued", min_depth=5, status=PaperStatus.QUEUED
    )
    db.add(QueueItem(paper_id=beyond_with_item.id, state=QueueItemState.QUEUED))
    # Beyond max depth but already resolved (e.g. it finished before the depth was lowered):
    # visible.
    beyond_ready = await _paper(db, "Beyond-depth ready", min_depth=5, status=PaperStatus.READY)
    await _mark_resolved(db, beyond_ready)
    # Re-resolved by a reprocess: status back to ``resolving``, ``last_completed_step`` reset —
    # but the resolve step completed once, so it stays listed (R4).
    re_resolved = await _paper(db, "Re-resolving paper", min_depth=0, status=PaperStatus.RESOLVING)
    re_resolved.last_completed_step = None
    await _mark_resolved(db, re_resolved)
    await db.flush()

    # (Assert on membership, not equality: other db tests may have committed rows.)
    body = PaperListResponse.model_validate((await client.get("/api/v1/papers")).json())
    ids = {item.id for item in body.items}
    assert {seed.id, beyond_ready.id, re_resolved.id} <= ids
    assert unresolved.id not in ids
    assert unexplored.id not in ids
    assert beyond_with_item.id not in ids

    shown = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"show_unexplored": "true"})).json()
    )
    shown_ids = {item.id for item in shown.items}
    assert {unresolved.id, unexplored.id, beyond_with_item.id} <= shown_ids


async def test_list_papers_unexplored_filter_composes_with_the_others(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _paper(db, "Alpha seed", min_depth=0, status=PaperStatus.READY)
    unexplored = await _paper(db, "Zzq beyond-depth stub", min_depth=9, status=PaperStatus.QUEUED)
    await db.flush()

    # A search still hides the unresolved stub by default ...
    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "Zzq"})).json()
    )
    assert body.items == []
    # ... and show_unexplored brings it back together with the search.
    body = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "Zzq", "show_unexplored": "true"})).json()
    )
    assert [item.id for item in body.items] == [unexplored.id]
