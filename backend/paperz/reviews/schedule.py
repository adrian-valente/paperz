"""The nightly review schedule (``settings['reviews.schedule']``; design §6.8;
planning/2026-11-30-sprint-3.md T34).

The schedule is a runtime setting, so it is read from the ``settings`` table on every tick — a
change applies without a restart. Readers validate the stored JSON with
:class:`~paperz.contracts.labels.ReviewSchedule` and fall back to its defaults when the row is
missing or invalid (a bad row must never break the worker), which is also what migration 0012
seeds.

The build runs **at most once per local calendar day**, at or after ``hour`` in ``timezone``:
the worker's periodic tick (every 15 minutes) calls :func:`is_due` with the current time, and
the once-per-day guard itself lives in the database (``review_build_runs`` + an advisory lock —
see :mod:`paperz.reviews.engine`).
"""

import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SettingKey
from paperz.contracts.labels import ReviewSchedule
from paperz.models.ops import Setting

__all__ = [
    "get_review_schedule",
    "is_due",
    "local_date",
    "next_run_at",
    "set_review_schedule",
]

logger = logging.getLogger("paperz.reviews.schedule")


async def get_review_schedule(session: AsyncSession) -> ReviewSchedule:
    """The effective ``reviews.schedule`` value: the stored row validated with
    :class:`ReviewSchedule`, or the defaults when the row is missing or invalid."""
    value = (
        await session.execute(
            select(Setting.value).where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
        )
    ).scalar_one_or_none()
    if value is None:
        return ReviewSchedule()
    try:
        return ReviewSchedule.model_validate(value)
    except ValidationError:
        logger.warning(
            "invalid reviews.schedule settings value %r; falling back to the defaults", value
        )
        return ReviewSchedule()


async def set_review_schedule(session: AsyncSession, schedule: ReviewSchedule) -> None:
    """Upsert the ``reviews.schedule`` settings row (the route commits)."""
    row = await session.get(Setting, SettingKey.REVIEWS_SCHEDULE)
    if row is None:
        session.add(
            Setting(key=SettingKey.REVIEWS_SCHEDULE, value=schedule.model_dump(mode="json"))
        )
    else:
        row.value = schedule.model_dump(mode="json")
    await session.flush()


def _local(now: datetime, schedule: ReviewSchedule) -> datetime:
    return now.astimezone(ZoneInfo(schedule.timezone))


def is_due(schedule: ReviewSchedule, now: datetime) -> bool:
    """Whether the nightly run is due at ``now``: the schedule is enabled and the local time in
    ``schedule.timezone`` is at/after ``hour`` (minute granularity of the hour)."""
    if not schedule.enabled:
        return False
    return _local(now, schedule).hour >= schedule.hour


def local_date(schedule: ReviewSchedule, now: datetime) -> date:
    """The local calendar date of ``now`` in the schedule's timezone (the once-per-day guard is
    keyed on this date)."""
    return _local(now, schedule).date()


def next_run_at(schedule: ReviewSchedule, now: datetime) -> datetime | None:
    """The next scheduled nightly run as a UTC datetime: today at ``hour`` local when that is
    still ahead, else tomorrow at ``hour`` local. ``None`` when the schedule is disabled."""
    if not schedule.enabled:
        return None
    local = _local(now, schedule)
    candidate = local.replace(hour=schedule.hour, minute=0, second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC)
