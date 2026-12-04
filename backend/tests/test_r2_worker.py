"""R2 tests: no periodic review task in the worker (design §6.8 as changed by R2 — review pages
are built only on explicit request).

``register_maintenance_tasks`` must register the manual ``review-build`` task on the
``maintenance`` lane but **no** periodic review-schedule tick: the periodic tasks are the daily
``evict-expired-cache`` and, since sprint 4 (T48, off by default via ``settings['pdf.research']``),
the ``pdf-research`` re-search — never a review build. No code path starts a review build by
itself anymore.
"""

import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.queue.registry import MAINTENANCE_QUEUE
from paperz.reviews.jobs import REVIEW_BUILD_TASK
from paperz.worker import (
    EVICT_EXPIRED_CACHE_CRON,
    EVICT_EXPIRED_CACHE_TASK,
    PDF_RESEARCH_CRON,
    PDF_RESEARCH_TASK,
    register_maintenance_tasks,
)
from tests.test_t34_support import db_sm as db_sm  # fixture re-export

pytestmark = pytest.mark.db


async def test_no_periodic_review_tick_is_registered(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, db_sm)

    # The manual build task is there, on the maintenance lane.
    build = app.tasks[REVIEW_BUILD_TASK]
    assert build.queue == MAINTENANCE_QUEUE

    # The periodic tasks are the daily cache eviction and the T48 PDF re-search (off by
    # default) — no review-schedule tick.
    periodic = app.periodic_registry.periodic_tasks
    assert set(periodic) == {(EVICT_EXPIRED_CACHE_TASK, ""), (PDF_RESEARCH_TASK, "")}
    assert periodic[(EVICT_EXPIRED_CACHE_TASK, "")].cron == EVICT_EXPIRED_CACHE_CRON
    assert periodic[(PDF_RESEARCH_TASK, "")].cron == PDF_RESEARCH_CRON
    assert not any("review" in name for name, _ in periodic)
    assert not any("review" in name for name in app.tasks if name != REVIEW_BUILD_TASK)
