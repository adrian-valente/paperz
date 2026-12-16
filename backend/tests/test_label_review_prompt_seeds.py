"""Tests for the seed rows and migration ``0013_T31_label_review_prompts`` (plus 0022's
``label_paper`` v2 activation).

Database tests (``@pytest.mark.db``, run against this worktree's migrated test database inside a
rolled-back transaction):

- at head, the label/review template rows exist with exactly the shipped text — ``label_paper``
  at version 2 active (0022) with version 1 kept inactive, the other four tasks at version 1
  active;
- :func:`paperz.llm.defaults.ensure_defaults` re-inserts them when missing, is idempotent, never
 re-activates a deactivated row and never overwrites a user-edited row;
- migration 0013's ``upgrade``/``downgrade`` run up/down/up cleanly (driven in-process through
 alembic's ``Operations.context``, so no subprocess is needed), insert only missing
 ``(task, version)`` rows, and leave user-edited rows alone on downgrade.

The migration file ships with ``down_revision = "0012"`` (migration, written in parallel;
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
from paperz.llm.defaults.labels import LABEL_PAPER_TEMPLATE_V2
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
    """``{task: (version, active, system, user)}`` — with several rows per task (label_paper
    carries v1 + v2 at head), the highest version wins."""
    rows = (
        await db_session.execute(
            sa.text(
                'SELECT task::text, version, active, system, "user" FROM prompt_templates '
                "ORDER BY 1, 2"
            )
        )
    ).all()
    out: dict[str, tuple[int, bool, str, str]] = {}
    for task, version, active, system, user in rows:
        out[str(task)] = (int(version), bool(active), str(system), str(user))
    return out


async def _template_row(db_session: AsyncSession, task: str, version: int) -> tuple[bool, str, str]:
    row = (
        await db_session.execute(
            sa.text(
                'SELECT active, system, "user" FROM prompt_templates '
                "WHERE task::text = :task AND version = :version"
            ),
            {"task": task, "version": version},
        )
    ).one()
    return bool(row[0]), str(row[1]), str(row[2])


async def _count(db_session: AsyncSession) -> int:
    count = (
        await db_session.execute(sa.text("SELECT count(*) FROM prompt_templates"))
    ).scalar_one()
    return int(count)


@pytest.mark.db
async def test_head_seeds_the_label_review_templates(db_session: AsyncSession) -> None:
    """``make test`` runs ``alembic upgrade head``, so the label/review rows with the shipped
    text must be present: ``label_paper`` at v2 active (0022) with v1 kept inactive, the other
    four tasks at v1 active."""
    rows = await _template_rows(db_session)
    # 14 rows over 12 tasks (classify_type carries 0011's v2, label_paper carries 0022's v2):
    # 0008's five + 0011's classify_type v2 + 0013's five + 0022's label_paper v2 + 0018's one
    # + 0026's chat v1
    assert await _count(db_session) == 14
    assert len(rows) == 12
    for template in LABEL_REVIEW_TEMPLATES:
        if template.task is LlmTask.LABEL_PAPER:
            # v1 kept inactive, v2 active with the shipped v2 text
            assert await _template_row(db_session, "label_paper", 1) == (
                False,
                template.system,
                template.user,
            )
            assert await _template_row(db_session, "label_paper", 2) == (
                True,
                LABEL_PAPER_TEMPLATE_V2.system,
                LABEL_PAPER_TEMPLATE_V2.user,
            )
        else:
            version, active, system, user = rows[template.task.value]
            assert (version, active) == (1, True)
            assert system == template.system
            assert user == template.user


@pytest.mark.db
async def test_ensure_defaults_seeds_the_label_review_rows_idempotently(
    db_session: AsyncSession,
) -> None:
    table = prompt_templates_table
    # delete every row of the five label/review tasks (label_paper carries v1 + v2 at head)
    await db_session.execute(table.delete().where(table.c.task.in_(NEW_TASKS)))
    assert await _count(db_session) == 8

    await ensure_defaults(db_session)
    assert await _count(db_session) == 14
    rows = await _template_rows(db_session)
    for template in LABEL_REVIEW_TEMPLATES:
        if template.task is not LlmTask.LABEL_PAPER:
            assert rows[template.task.value] == (1, True, template.system, template.user)
    # label_paper: v1 inactive, v2 active with the shipped v2 text
    assert await _template_row(db_session, "label_paper", 1) == (
        False,
        LABEL_REVIEW_TEMPLATES[0].system,
        LABEL_REVIEW_TEMPLATES[0].user,
    )
    assert await _template_row(db_session, "label_paper", 2) == (
        True,
        LABEL_PAPER_TEMPLATE_V2.system,
        LABEL_PAPER_TEMPLATE_V2.user,
    )

    # second run: no duplicates
    await ensure_defaults(db_session)
    assert await _count(db_session) == 14

    # a user-deactivated v1 stays deactivated (v2 stays active; nothing is re-activated)
    await db_session.execute(
        table.update()
        .where(table.c.task == LlmTask.LABEL_PAPER, table.c.version == 1)
        .values(active=False)
    )
    await ensure_defaults(db_session)
    assert (await _template_row(db_session, "label_paper", 1))[0] is False
    assert (await _template_row(db_session, "label_paper", 2))[0] is True
    assert await _count(db_session) == 14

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
    assert await _count(db_session) == 14


@pytest.mark.db
async def test_migration_0013_up_down_up(db_session: AsyncSession) -> None:
    mig = _load_migration_0013()
    assert mig.revision == "0013"
    # Ships as "0012" (T29's migration, written in parallel; the integrator chains it at merge).
    # In a worktree where 0012 does not exist yet, the local head "0011" is used so alembic can
    # run at all (a dangling down_revision crashes every alembic command).
    assert mig.down_revision in ("0011", "0012")

    # Simulate a pre-0022 database (no label_paper v2 row): 0013 runs alone there.
    await db_session.execute(
        prompt_templates_table.delete().where(
            prompt_templates_table.c.task == LlmTask.LABEL_PAPER,
            prompt_templates_table.c.version == 2,
        )
    )
    assert await _count(db_session) == 13
    # at head the rows exist; downgrade removes exactly the five shipped v1 rows
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 8
    rows = await _template_rows(db_session)
    assert not ({t.value for t in NEW_TASKS} & set(rows))

    # upgrade brings them back with the shipped text
    await _run_migration(db_session, mig.upgrade)
    assert await _count(db_session) == 13
    rows = await _template_rows(db_session)
    for template in LABEL_REVIEW_TEMPLATES:
        assert rows[template.task.value] == (1, True, template.system, template.user)

    # upgrade is idempotent (only missing (task, version) rows are inserted)
    await _run_migration(db_session, mig.upgrade)
    assert await _count(db_session) == 13

    # down/up again
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 8
    await _run_migration(db_session, mig.upgrade)
    assert await _count(db_session) == 13


@pytest.mark.db
async def test_migration_0013_never_touches_existing_rows(db_session: AsyncSession) -> None:
    """A row that already exists for a (task, version) is left alone by upgrade — even when it is
    user-edited and inactive — and a user-edited row survives downgrade (matched by text)."""
    mig = _load_migration_0013()
    table = prompt_templates_table

    # pre-0022 state again (no v2 row), so 0013's active-v1 re-insert does not collide with it
    await db_session.execute(
        prompt_templates_table.delete().where(
            prompt_templates_table.c.task == LlmTask.LABEL_PAPER,
            prompt_templates_table.c.version == 2,
        )
    )
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 8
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
        await _count(db_session) == 13
    )  # the other rows were inserted, label_paper not duplicated
    assert await _template_row(db_session, "label_paper", 1) == (
        False,
        "USER EDITED",
        LABEL_REVIEW_TEMPLATES[0].user,
    )

    # downgrade does not delete the user-edited row (system text differs from the shipped one)
    await _run_migration(db_session, mig.downgrade)
    assert await _count(db_session) == 9
    assert (await _template_row(db_session, "label_paper", 1))[1] == "USER EDITED"
    rows = await _template_rows(db_session)
    assert not ({"label_dedup", "review_update", "review_notes", "review_rebuild"} & set(rows))
