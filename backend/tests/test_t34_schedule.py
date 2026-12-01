"""T34 tests: the review schedule — reading/validation, due/not due across timezones, the
once-per-day guard (including two concurrent ticks starting exactly one run), and the nightly
run started by the periodic tick (design §6.8; planning/2026-11-30-sprint-3.md T34).

Frozen clock, no sleeping. The once-per-day concurrency test uses real commits on two separate
connections (the advisory lock only exists across connections), so it cleans up after itself.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SettingKey
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.labels import ReviewSchedule, ReviewTrigger
from paperz.core.settings import Settings
from paperz.models.ops import Setting
from paperz.models.reviews import ReviewBuildRun, ReviewPage
from paperz.reviews.engine import ReviewEngine
from paperz.reviews.schedule import (
    get_review_schedule,
    is_due,
    local_date,
    next_run_at,
    set_review_schedule,
)
from tests.test_t34_support import (
    FROZEN_NOW,
    Clock,
    add_paper_label,
    default_llm,
    make_label,
    make_paper,
    make_pool,
    make_summary,
    review_prompts,
)
from tests.test_t34_support import (
    clock as clock,  # fixture re-export
)
from tests.test_t34_support import (
    db_sm as db_sm,  # fixture re-export
)
from tests.test_t34_support import (
    engine as engine,  # fixture re-export
)
from tests.test_t34_support import (
    llm as llm,  # fixture re-export
)
from tests.test_t34_support import (
    publisher as publisher,  # fixture re-export
)

pytestmark = pytest.mark.db


# --------------------------------------------------------------------------- pure schedule math


def test_is_due_at_and_after_the_local_hour() -> None:
    schedule = ReviewSchedule(enabled=True, hour=3, timezone="Europe/Paris")
    # 2026-12-02 03:00 UTC is 04:00 in Paris: due.
    assert is_due(schedule, datetime(2026, 12, 2, 3, 0, tzinfo=UTC))
    # 01:30 UTC is 02:30 in Paris: not due.
    assert not is_due(schedule, datetime(2026, 12, 2, 1, 30, tzinfo=UTC))
    # exactly 02:00 UTC = 03:00 Paris: due (at the hour).
    assert is_due(schedule, datetime(2026, 12, 2, 2, 0, tzinfo=UTC))
    assert not is_due(ReviewSchedule(enabled=False, hour=0, timezone="UTC"), FROZEN_NOW)


def test_is_due_across_timezones() -> None:
    # 03:00 UTC is 22:00 the previous day in New York.
    schedule = ReviewSchedule(enabled=True, hour=23, timezone="America/New_York")
    assert not is_due(schedule, datetime(2026, 12, 2, 3, 0, tzinfo=UTC))
    schedule = ReviewSchedule(enabled=True, hour=22, timezone="America/New_York")
    assert is_due(schedule, datetime(2026, 12, 2, 3, 0, tzinfo=UTC))


def test_local_date_uses_the_schedule_timezone() -> None:
    schedule = ReviewSchedule(timezone="America/New_York")
    assert (
        local_date(schedule, datetime(2026, 12, 2, 3, 0, tzinfo=UTC))
        == datetime(2026, 12, 1).date()
    )
    schedule = ReviewSchedule(timezone="Asia/Tokyo")
    assert (
        local_date(schedule, datetime(2026, 12, 2, 3, 0, tzinfo=UTC))
        == datetime(2026, 12, 2).date()
    )


def test_next_run_at_today_or_tomorrow_in_the_schedule_timezone() -> None:
    schedule = ReviewSchedule(enabled=True, hour=3, timezone="Europe/Paris")
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)  # 02:00 Paris: before 03:00
    assert next_run_at(schedule, now) == datetime(2026, 12, 2, 2, 0, tzinfo=UTC)  # 03:00 Paris
    now = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)  # 04:00 Paris: after 03:00
    assert next_run_at(schedule, now) == datetime(
        2026, 12, 3, 2, 0, tzinfo=UTC
    )  # tomorrow 03:00 Paris
    # New York: 03:00 UTC = 22:00 previous day; next 23:00 NY is 2026-12-02 04:00 UTC.
    schedule = ReviewSchedule(enabled=True, hour=23, timezone="America/New_York")
    assert next_run_at(schedule, datetime(2026, 12, 2, 3, 0, tzinfo=UTC)) == datetime(
        2026, 12, 2, 4, 0, tzinfo=UTC
    )
    assert next_run_at(ReviewSchedule(enabled=False), FROZEN_NOW) is None


# --------------------------------------------------------------------------- settings round-trip


async def test_get_review_schedule_reads_the_seeded_row(db_session: AsyncSession) -> None:
    schedule = await get_review_schedule(db_session)
    assert schedule == ReviewSchedule()  # the 0012 seed: enabled, 03:00 Europe/Paris


async def test_get_review_schedule_falls_back_to_defaults_on_invalid_row(
    db_session: AsyncSession,
) -> None:
    await db_session.execute(
        update(Setting)
        .where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
        .values(value={"enabled": "yes", "hour": 99})
    )
    assert await get_review_schedule(db_session) == ReviewSchedule()


async def test_set_review_schedule_upserts(db_session: AsyncSession) -> None:
    schedule = ReviewSchedule(enabled=True, hour=22, timezone="America/New_York")
    await set_review_schedule(db_session, schedule)
    assert await get_review_schedule(db_session) == schedule
    # upsert, not insert: a second write replaces the row
    await set_review_schedule(db_session, ReviewSchedule(enabled=False, hour=1, timezone="UTC"))
    rows = (
        await db_session.execute(select(Setting).where(Setting.key == SettingKey.REVIEWS_SCHEDULE))
    ).all()
    assert len(rows) == 1
    assert await get_review_schedule(db_session) == ReviewSchedule(
        enabled=False, hour=1, timezone="UTC"
    )


async def test_unknown_timezone_is_rejected() -> None:
    with pytest.raises(ValueError):
        ReviewSchedule(timezone="Mars/Olympus_Mons")


# --------------------------------------------------------------------------- the tick


async def _set_schedule(db_session: AsyncSession, schedule: ReviewSchedule) -> None:
    await db_session.execute(
        update(Setting)
        .where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
        .values(value=schedule.model_dump(mode="json"))
    )


async def test_tick_not_due_before_the_local_hour(
    db_session: AsyncSession, engine: ReviewEngine
) -> None:
    await _set_schedule(db_session, ReviewSchedule(enabled=True, hour=23, timezone="UTC"))
    assert await engine.maybe_start_nightly() is None
    assert (await db_session.execute(select(ReviewBuildRun))).all() == []


async def test_tick_disabled_never_starts(db_session: AsyncSession, engine: ReviewEngine) -> None:
    await _set_schedule(db_session, ReviewSchedule(enabled=False, hour=0, timezone="UTC"))
    assert await engine.maybe_start_nightly() is None


async def test_tick_due_starts_the_nightly_run_and_builds_pending_labels(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient, clock: Clock
) -> None:
    await _set_schedule(db_session, ReviewSchedule(enabled=True, hour=3, timezone="UTC"))
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "diffusion")
    paper = await make_paper(db_session, "p1", title="Diffusion paper")
    await make_summary(db_session, paper)
    await add_paper_label(db_session, paper, label, at=FROZEN_NOW)

    run_id = await engine.maybe_start_nightly()
    assert run_id is not None
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.content_md == "# Review\n\nUpdated by the librarian."
    assert page.built_through == FROZEN_NOW
    assert page.last_built_at == FROZEN_NOW
    run = await db_session.get(ReviewBuildRun, run_id)
    assert run is not None and run.trigger == ReviewTrigger.NIGHTLY
    assert run.labels_built == 1 and run.finished_at is not None


async def test_schedule_change_applies_without_restart(
    db_session: AsyncSession, engine: ReviewEngine
) -> None:
    """The tick re-reads the setting on every call: not due at hour 23, due once it is hour 0."""
    await _set_schedule(db_session, ReviewSchedule(enabled=True, hour=23, timezone="UTC"))
    assert await engine.maybe_start_nightly() is None
    await _set_schedule(db_session, ReviewSchedule(enabled=True, hour=0, timezone="UTC"))
    assert await engine.maybe_start_nightly() is not None


async def test_nightly_runs_once_per_local_day(
    db_session: AsyncSession, engine: ReviewEngine, clock: Clock
) -> None:
    await _set_schedule(db_session, ReviewSchedule(enabled=True, hour=0, timezone="UTC"))
    first = await engine.maybe_start_nightly()
    assert first is not None
    # Same local day, still due: no second run.
    assert await engine.maybe_start_nightly() is None
    runs = (await db_session.execute(select(ReviewBuildRun))).scalars().all()
    assert len(runs) == 1
    # Next local day: due again.
    clock.advance(days=1)
    second = await engine.maybe_start_nightly()
    assert second is not None and second != first
    runs = (await db_session.execute(select(ReviewBuildRun))).scalars().all()
    assert len(runs) == 2


async def test_once_per_day_guard_is_timezone_aware(
    db_session: AsyncSession, engine: ReviewEngine, clock: Clock
) -> None:
    # 03:00 UTC is still 2026-12-01 in New York: a run started "today UTC" does not count as
    # started on the New York local date.
    await _set_schedule(
        db_session, ReviewSchedule(enabled=True, hour=0, timezone="America/New_York")
    )
    assert await engine.maybe_start_nightly() is not None  # 22:00 on 12-01 in New York
    clock.advance(hours=5)  # 08:00 UTC = 03:00 on 12-02 in New York: new local date
    assert await engine.maybe_start_nightly() is not None
    runs = (await db_session.execute(select(ReviewBuildRun))).scalars().all()
    assert len(runs) == 2


# --------------------------------------------------------------------------- the concurrency guard


@pytest.fixture
async def committed_engines(settings: Settings, clock: Clock) -> AsyncIterator[list[ReviewEngine]]:
    """Two engines on two separate connections (real commits — the advisory lock only exists
    across connections), with the schedule pinned to "due all day UTC" and ``review_build_runs``
    cleaned before and after."""
    engines: list[ReviewEngine] = []
    dbs: list[AsyncEngine] = []
    for _ in range(2):
        db_engine = create_async_engine(settings.database_url, poolclass=NullPool)
        sm = async_sessionmaker(db_engine, expire_on_commit=False)
        dbs.append(db_engine)
        engines.append(ReviewEngine(sm, llm=default_llm(), prompts=review_prompts(), clock=clock))
    original = None
    async with engines[0]._sessionmaker.begin() as session:
        original = (
            await session.execute(
                select(Setting.value).where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
            )
        ).scalar_one()
        await session.execute(delete(ReviewBuildRun))
        await session.execute(
            update(Setting)
            .where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
            .values(
                value=ReviewSchedule(enabled=True, hour=0, timezone="UTC").model_dump(mode="json")
            )
        )
    try:
        yield engines
    finally:
        async with engines[0]._sessionmaker.begin() as session:
            await session.execute(delete(ReviewBuildRun))
            await session.execute(
                update(Setting)
                .where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
                .values(value=original)
            )
        for db_engine in dbs:
            await db_engine.dispose()


async def test_two_concurrent_ticks_start_exactly_one_nightly_run(
    committed_engines: list[ReviewEngine], clock: Clock, settings: Settings
) -> None:
    results = await asyncio.gather(*(engine.maybe_start_nightly() for engine in committed_engines))
    started = [r for r in results if r is not None]
    assert len(started) == 1
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as session:
        runs = (
            (
                await session.execute(
                    select(ReviewBuildRun).where(ReviewBuildRun.trigger == ReviewTrigger.NIGHTLY)
                )
            )
            .scalars()
            .all()
        )
    assert len(runs) == 1
    assert runs[0].id == started[0]
    await engine.dispose()


# --------------------------------------------------------------------------- worker registration


async def test_review_tasks_are_registered_on_the_maintenance_lane(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """T34 wiring in ``paperz.worker.register_maintenance_tasks``: the periodic tick and the
    manual build task run on the ``maintenance`` queue, like the daily evict task."""
    from procrastinate import App
    from procrastinate.testing import InMemoryConnector

    from paperz.queue.registry import MAINTENANCE_QUEUE
    from paperz.reviews.jobs import (
        REVIEW_BUILD_TASK,
        REVIEW_SCHEDULE_TICK_TASK,
        REVIEW_TICK_CRON,
    )
    from paperz.worker import register_maintenance_tasks

    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, db_sm)
    tick = app.tasks[REVIEW_SCHEDULE_TICK_TASK]
    assert tick.queue == MAINTENANCE_QUEUE
    periodic = app.periodic_registry.periodic_tasks[(REVIEW_SCHEDULE_TICK_TASK, "")]
    assert periodic.cron == REVIEW_TICK_CRON == "*/15 * * * *"
    assert periodic.task is tick
    build = app.tasks[REVIEW_BUILD_TASK]
    assert build.queue == MAINTENANCE_QUEUE


async def test_registered_tick_task_starts_the_nightly_run(
    db_session: AsyncSession, db_sm: async_sessionmaker[AsyncSession]
) -> None:
    """Calling the registered tick task (as the worker's periodic deferrer does) runs the
    engine: with the schedule due and no pending labels it starts and finishes an empty run."""
    from procrastinate import App
    from procrastinate.testing import InMemoryConnector

    from paperz.reviews.jobs import REVIEW_SCHEDULE_TICK_TASK
    from paperz.worker import register_maintenance_tasks

    await _set_schedule(db_session, ReviewSchedule(enabled=True, hour=0, timezone="UTC"))
    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, db_sm)
    task = app.tasks[REVIEW_SCHEDULE_TICK_TASK]
    result = await task(timestamp=1_800_000_000)
    assert result is not None  # the run id
    runs = (await db_session.execute(select(ReviewBuildRun))).scalars().all()
    assert len(runs) == 1
    assert runs[0].trigger == ReviewTrigger.NIGHTLY
    assert runs[0].labels_built == 0 and runs[0].finished_at is not None
