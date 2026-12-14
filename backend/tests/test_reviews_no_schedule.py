"""No periodic review task in the worker: review pages are built only on explicit request
(design §6.8).

``register_maintenance_tasks`` must register the manual ``review-build`` task on the
``maintenance`` lane but **no** periodic review-schedule tick: the periodic tasks are the daily
``blob-gc`` and ``evict-expired-cache`` jobs and the optional ``pdf-research`` re-search (off by
default via ``settings['pdf.research']``) — never a review build. No code path starts a review
build by itself.
"""

import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.queue.registry import MAINTENANCE_QUEUE
from paperz.reviews.jobs import REVIEW_BUILD_TASK
from paperz.worker import (
    BLOB_GC_CRON,
    BLOB_GC_TASK,
    EVICT_EXPIRED_CACHE_CRON,
    EVICT_EXPIRED_CACHE_TASK,
    PDF_RESEARCH_CRON,
    PDF_RESEARCH_TASK,
    REMOVE_OLD_JOBS_CRON,
    REMOVE_OLD_JOBS_TASK,
    register_maintenance_tasks,
)
from tests.test_reviews_support import db_sm as db_sm  # fixture re-export

pytestmark = pytest.mark.db


async def test_no_periodic_review_tick_is_registered(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, db_sm)

    # The manual build task is there, on the maintenance lane.
    build = app.tasks[REVIEW_BUILD_TASK]
    assert build.queue == MAINTENANCE_QUEUE

    # The periodic tasks are the daily blob GC and cache eviction and the PDF re-search (off by
    # default) — no review-schedule tick.
    periodic = app.periodic_registry.periodic_tasks
    assert set(periodic) == {
        (BLOB_GC_TASK, ""),
        (EVICT_EXPIRED_CACHE_TASK, ""),
        (PDF_RESEARCH_TASK, ""),
        (REMOVE_OLD_JOBS_TASK, ""),
    }
    assert periodic[(BLOB_GC_TASK, "")].cron == BLOB_GC_CRON
    assert periodic[(EVICT_EXPIRED_CACHE_TASK, "")].cron == EVICT_EXPIRED_CACHE_CRON
    assert periodic[(PDF_RESEARCH_TASK, "")].cron == PDF_RESEARCH_CRON
    assert periodic[(REMOVE_OLD_JOBS_TASK, "")].cron == REMOVE_OLD_JOBS_CRON
    # the reference-search job is periodic on its own lane (registered separately)
    assert not any("review" in name for name, _ in periodic)
    assert not any("review" in name for name in app.tasks if name != REVIEW_BUILD_TASK)
