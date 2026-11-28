"""The ``exploration.max_depth`` runtime setting (design §4.6, §6.6; C1).

The setting lives in the ``settings`` table (seeded by migration 0002, changed to **1** by
migration 0006 — depth 1 is the permanent default since the sprint-1 close decision). Every
consumer that needs the *current* max depth (the explore step, ``POST /papers`` run creation,
exploration-run counts) reads it through :func:`exploration_max_depth`, so the fallback when the
row is missing is defined exactly once.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SettingKey
from paperz.models.ops import Setting

__all__ = ["DEFAULT_EXPLORATION_MAX_DEPTH", "exploration_max_depth"]

#: Fallback when the ``settings`` row is missing (migration 0006 seeds 1).
DEFAULT_EXPLORATION_MAX_DEPTH = 1


async def exploration_max_depth(session: AsyncSession) -> int:
    """The configured ``exploration.max_depth`` (design §6.6), default
    :data:`DEFAULT_EXPLORATION_MAX_DEPTH`."""
    value = (
        await session.execute(
            select(Setting.value).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
        )
    ).scalar_one_or_none()
    if value is None:
        return DEFAULT_EXPLORATION_MAX_DEPTH
    try:
        return int(value)
    except (TypeError, ValueError):
        return DEFAULT_EXPLORATION_MAX_DEPTH
