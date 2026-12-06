"""Tests for the sprint-3 seed rows and migration ``0013_T31_label_review_prompts`` (T31).

Database tests (``@pytest.mark.db``, run against this worktree's migrated test database inside a
rolled-back transaction):

- at head, the five label/review template rows exist, version 1, active, with exactly the shipped
  text;
- :func:`paperz.llm.defaults.ensure_defaults` re-inserts them when missing, is idempotent, never
  re-activates a deactivated row and never overwrites a user-edited row;
- migration 0013's ``upgrade``/``downgrade`` run up/down/up cleanly (driven in-process through
  alembic's ``Operations.context``, so no subprocess is needed), insert only missing
  ``(task, version)`` rows, and leave user-edited rows alone on downgrade.

The migration file ships with ``down_revision = "0012"`` (T29's migration, written in parallel;
the integrator chains it at merge), so these tests drive the module's functions directly instead
of shelling out to ``alembic``.
"""

import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.llm.defaults import LABEL_REVIEW_TEMPLATES, ensure_defaults
from paperz.llm.defaults.seed import label_review_seed_rows, prompt_templates_table

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_DIR / "alembic" / "versions" / "0013_T31_label_review_prompts.py"

NEW_TASKS = [t.task for t in LABEL_REVIEW_TEMPLATES]


def _load_migration_0013() -> Any:
    spec = importlib.util.spec_from_file_location("t31_migration_0013", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_migration_sync(sync_conn: Any, fn: Callable[[], None]) -> None:
    ctx = MigrationContext.configure(sync_conn)
    with Operations.context(ctx):
        fn()


async def _run_migration(db_session: AsyncSession, fn: Callable[[], None]) -> None:
    conn = db_session.bind
    assert isinstance(conn, AsyncConnection)
    await conn.run_sync(lambda sync_conn: _run_migration_sync(sync_conn, fn))


async def _template_rows(db_session: AsyncSession) -> dict[str, tuple[int, bool, str, str]]:
    rows = (
        await db_session.execute(
            sa.text(
                'SELECT task::text, version, active, system, "user" FROM prompt_templates '
                "ORDER BY 1, 2"
            )
        )
    ).all()
    return {
        str(task): (int(version), bool(active), str(system), str(user))
        for task, version, active, system, user in rows
    }


async def _count(db_session: AsyncSession) -> int:
    count = (
        await db_session.execute(sa.text("SELECT count(*) FROM prompt_templates"))
    ).scalar_one()
    return int(count)


@pytest.mark.db
async def test_head_seeds_the_five_label_review_templates(db_session: AsyncSession) -> None:
    """``make test`` runs ``alembic upgrade head`` (chain ... -> 0011 -> 0013), so the five
    version-1 active label/review rows with the shipped text must be present."""
    rows = await _template_rows(db_session)
    # 12 rows over 11 tasks (classify_type carries 0011's v2 next to the v1):
    # 0008's five + 0011's classify_type v2 + 0013's five + 0018's check_references
    assert await _count(db_session) == 12
    assert len(rows) == 11
    for template in LABEL_REVIEW_TEMPLATES:
        version, active, system, user = rows[template.task.value]
        assert (version, active) == (1, True)
        assert system == template.system
        assert user == template.user


@pytest.mark.db
async def test_ensure_defaults_seeds_the_label_review_rows_idempotently(
    db_session: AsyncSession,
) -> None:
    table = prompt_templates_table
    await db_session.execute(table.delete().where(table.c.task.in_(NEW_TASKS)))
    assert await _count(db_session) == 7

    await ensure_defaults(db_session)
    assert await _count(db_session) == 12
    rows = await _template_rows(db_session)
    for template in LABEL_REVIEW_TEMPLATES:
        assert rows[template.task.value] == (1, True, template.system, template.user)

    # second run: no duplicates
    await ensure_defaults(db_session)
    assert await _count(db_session) == 12

    # a deactivated row stays deactivated
    await db_session.execute(
        table.update()
        .where(table.c.task == LlmTask.LABEL_PAPER, table.c.version == 1)
        .values(active=False)
    )
    await ensure_defaults(db_session)
    rows = await _template_rows(db_session)
    assert rows["label_paper"][0:2] == (1, False)
    assert await _count(db_session) == 12

    # a user-edited row is never overwritten (the (task, version) pair exists, so nothing is
    # re-inserted and the text stays)
    await db_session.execute(
        table.update()
        .where(table.c.task == LlmTask.REVIEW_UPDATE, table.c.version == 1)
        .values(system="USER EDITED", active=True)
    )
    await ensure_defaults(db_session)
    rows = await _template_rows(db_session)
    assert rows["review_update"][2] == "USER EDITED"

    # a deleted row is re-inserted
    await db_session.execute(
        table.delete().where(table.c.task == LlmTask.LABEL_DEDUP, table.c.version == 1)
    )
    await ensure_defaults(db_session)
    rows = await _template_rows(db_session)
    assert rows["label_dedup"] == (
        1,
        True,
        LABEL_REVIEW_TEMPLATES[1].system,
        LABEL_REVIEW_TEMPLATES[1].user,
    )
    assert await _count(db_session) == 12


@pytest.mark.db
async def test_migration_0013_up_down_up(db_session: AsyncSession) -> None:
    mig = _load_migration_0013()
    assert mig.revision == "0013"
    # Ships as "0012" (T29's migration, written in parallel; the integrator chains it at merge).
    # In a worktree where 0012 does not exist yet, the local head "0011" is used so alembic can
    # run at all (a dangling down_revision crashes every alembic command).
    assert mig.down_revision in ("0011", "0012")

    # at head the rows exist; downgrade removes exactly the five shipped rows
    assert await _count(db_session) == 12
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 7
    rows = await _template_rows(db_session)
    assert not ({t.value for t in NEW_TASKS} & set(rows))

    # upgrade brings them back with the shipped text
    await _run_migration(db_session, mig.upgrade)
    assert await _count(db_session) == 12
    rows = await _template_rows(db_session)
    for template in LABEL_REVIEW_TEMPLATES:
        assert rows[template.task.value] == (1, True, template.system, template.user)

    # upgrade is idempotent (only missing (task, version) rows are inserted)
    await _run_migration(db_session, mig.upgrade)
    assert await _count(db_session) == 12

    # down/up again
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 7
    await _run_migration(db_session, mig.upgrade)
    assert await _count(db_session) == 12


@pytest.mark.db
async def test_migration_0013_never_touches_existing_rows(db_session: AsyncSession) -> None:
    """A row that already exists for a (task, version) is left alone by upgrade — even when it is
    user-edited and inactive — and a user-edited row survives downgrade (matched by text)."""
    mig = _load_migration_0013()
    table = prompt_templates_table

    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 7
    # simulate a user's own version-1 row for label_paper (edited, inactive)
    await db_session.execute(
        table.insert().values(
            **{
                **label_review_seed_rows()[0],
                "system": "USER EDITED",
                "active": False,
            }
        )
    )
    await _run_migration(db_session, mig.upgrade)
    assert (
        await _count(db_session) == 12
    )  # the other rows were inserted, label_paper not duplicated
    rows = await _template_rows(db_session)
    assert rows["label_paper"] == (1, False, "USER EDITED", LABEL_REVIEW_TEMPLATES[0].user)

    # downgrade does not delete the user-edited row (system text differs from the shipped one)
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 8
    rows = await _template_rows(db_session)
    assert rows["label_paper"][2] == "USER EDITED"
    assert not ({"label_dedup", "review_update", "review_notes", "review_rebuild"} & set(rows))
