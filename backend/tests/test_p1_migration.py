"""P1 migration tests: ``0011_P1_experiment_type`` up/down/up on throwaway databases.

Scenarios (the live DB already has user edits, so the migration must be careful):

(a) a pristine database (the active ``classify_type`` template is still exactly the shipped v1):
    upgrade head inserts the ``experiment`` type (v1, active) and the classify_type template v2
    and activates v2 (v1 deactivated); downgrade 0010 removes exactly those two rows and
    re-activates v1; upgrade head brings them back;
(b) a database where the user edited the active classify_type template and created an
    Observation v2 row: upgrade head still inserts ``experiment`` and the v2 row, but leaves the
    user's template active (v2 stays inactive) and never touches the user's taxonomy rows;
    downgrade removes only what the upgrade inserted;
(c) a database where the user already created their own ``experiment`` row: upgrade never
    overwrites it, downgrade never removes it.

Pattern copied from ``test_migrations.py`` / ``test_llm_defaults.py``: a throwaway database per
test, ``python -m alembic`` subprocesses with ``PAPERZ_DATABASE_URL`` pointing at it, and plain
SQL reads.
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings
from paperz.llm.defaults import EXPERIMENT
from paperz.llm.defaults.templates import (
    CLASSIFY_TYPE_SYSTEM,
    CLASSIFY_TYPE_SYSTEM_V2,
    CLASSIFY_TYPE_USER,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


class _ThrowawayDb:
    """A throwaway Postgres database plus alembic/SQL runners against it."""

    def __init__(self, settings: Settings) -> None:
        url = make_url(settings.database_url)
        self.admin_url = url.set(database="postgres").render_as_string(hide_password=False)
        self.db_name = f"paperz_p1_mig_{uuid.uuid4().hex[:12]}"
        self.url = url.set(database=self.db_name).render_as_string(hide_password=False)
        self.env = {**os.environ, "PAPERZ_DATABASE_URL": self.url}

    async def _admin(self, sql: str) -> None:
        engine = create_async_engine(self.admin_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(sa.text(sql))
        finally:
            await engine.dispose()

    async def create(self) -> None:
        await self._admin(f'CREATE DATABASE "{self.db_name}"')

    async def drop(self) -> None:
        await self._admin(f'DROP DATABASE IF EXISTS "{self.db_name}" WITH (FORCE)')

    async def alembic(self, *args: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            *args,
            cwd=BACKEND_DIR,
            env=self.env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{out.decode()}"

    async def sql(self, query: str) -> list[tuple[Any, ...]]:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return list((await conn.execute(sa.text(query))).all())
        finally:
            await engine.dispose()

    async def execute(self, statement: str) -> None:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.text(statement))
        finally:
            await engine.dispose()


PAPER_TYPE_COLUMNS = (
    "key, name, description, summary_schema, summary_instructions, "
    "secondary_fields, active, version"
)


async def _classify_type_rows(db: _ThrowawayDb) -> list[tuple[Any, ...]]:
    return await db.sql(
        'SELECT version, active, system, "user" FROM prompt_templates '
        "WHERE task = 'classify_type' ORDER BY version"
    )


@pytest.mark.db
async def test_0011_up_down_up_on_pristine_database(settings: Settings) -> None:
    """Scenario (a): the active classify_type template is still exactly the shipped v1, so
    upgrade activates v2; downgrade removes exactly the experiment row and the v2 row and
    re-activates v1; upgrade head restores the upgraded state."""
    db = _ThrowawayDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "head")

        types = await db.sql(f"SELECT {PAPER_TYPE_COLUMNS} FROM paper_types ORDER BY key")
        assert len(types) == 7
        experiment = next(r for r in types if r[0] == "experiment")
        _, name, description, schema, instructions, secondary, active, version = experiment
        assert (name, description, instructions) == (
            EXPERIMENT.name,
            EXPERIMENT.description,
            EXPERIMENT.summary_instructions,
        )
        assert schema == EXPERIMENT.summary_schema
        assert list(secondary) == list(EXPERIMENT.secondary_fields)
        assert active is True and version == 1

        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, False), (2, True)]
        assert rows[0][2] == CLASSIFY_TYPE_SYSTEM and rows[0][3] == CLASSIFY_TYPE_USER
        assert rows[1][2] == CLASSIFY_TYPE_SYSTEM_V2

        # downgrade 0010: exactly the inserted rows are removed, v1 is active again with its
        # exact shipped text
        await db.alembic("downgrade", "0010")
        types = await db.sql("SELECT key FROM paper_types ORDER BY key")
        assert [r[0] for r in types] == [
            "method",
            "observation",
            "opinion",
            "proof",
            "review",
            "theory",
        ]
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, True)]
        assert rows[0][2] == CLASSIFY_TYPE_SYSTEM and rows[0][3] == CLASSIFY_TYPE_USER

        # up again: the upgraded state is restored
        await db.alembic("upgrade", "head")
        assert await db.sql("SELECT count(*) FROM paper_types") == [(7,)]
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, False), (2, True)]
        assert rows[1][2] == CLASSIFY_TYPE_SYSTEM_V2
    finally:
        await db.drop()


@pytest.mark.db
async def test_0011_leaves_a_user_edited_template_and_taxonomy_rows_untouched(
    settings: Settings,
) -> None:
    """Scenario (b): the user edited the active classify_type template and created an Observation
    v2 row. Upgrade inserts experiment + the v2 template row but keeps the user's template active
    (v2 inactive) and never modifies the user's taxonomy rows; downgrade removes only what the
    upgrade inserted."""
    db = _ThrowawayDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0010")
        # the user's edits: an edited active classify_type prompt and their own Observation v2
        await db.execute(
            "UPDATE prompt_templates SET system = 'USER-EDITED SYSTEM: ' || system "
            "WHERE task = 'classify_type' AND active = true"
        )
        await db.execute(
            "UPDATE paper_types SET active = false WHERE key = 'observation' AND version = 1"
        )
        await db.execute(
            "INSERT INTO paper_types (key, name, description, summary_schema, "
            "summary_instructions, secondary_fields, active, version) VALUES ("
            "'observation', 'Observation v2 (user)', 'user-edited description', "
            "'{\"type\": \"object\"}'::jsonb, 'user instructions', ARRAY['caveats']::text[], "
            "true, 2)"
        )

        await db.alembic("upgrade", "head")

        # the experiment type was inserted (the user has none)
        experiment = await db.sql(
            "SELECT name, description, active, version FROM paper_types WHERE key = 'experiment'"
        )
        assert experiment == [(EXPERIMENT.name, EXPERIMENT.description, True, 1)]
        # the user's Observation v2 is untouched, and v1 stays inactive
        obs = await db.sql(
            "SELECT version, active, description FROM paper_types WHERE key = 'observation' "
            "ORDER BY version"
        )
        assert [(r[0], r[1]) for r in obs] == [(1, False), (2, True)]
        assert obs[1][2] == "user-edited description"
        assert await db.sql("SELECT count(*) FROM paper_types") == [(8,)]  # 6 + obs v2 + experiment

        # the v2 template row was inserted but stays INACTIVE: the active row is still the
        # user-edited v1
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, True), (2, False)]
        assert rows[0][2].startswith("USER-EDITED SYSTEM: ")
        assert rows[0][3] == CLASSIFY_TYPE_USER
        assert rows[1][2] == CLASSIFY_TYPE_SYSTEM_V2

        # downgrade 0010: removes exactly what the upgrade inserted; the user's rows stay
        await db.alembic("downgrade", "0010")
        assert await db.sql("SELECT count(*) FROM paper_types WHERE key = 'experiment'") == [(0,)]
        assert await db.sql("SELECT count(*) FROM paper_types") == [(7,)]  # 6 + obs v2
        obs = await db.sql(
            "SELECT version, active, description FROM paper_types WHERE key = 'observation' "
            "ORDER BY version"
        )
        assert [(r[0], r[1]) for r in obs] == [(1, False), (2, True)]
        assert obs[1][2] == "user-edited description"
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, True)]
        assert rows[0][2].startswith("USER-EDITED SYSTEM: ")  # still the user's edit, still active

        # up again: same conservative behavior (v2 inserted inactive, user template stays active)
        await db.alembic("upgrade", "head")
        assert await db.sql("SELECT count(*) FROM paper_types WHERE key = 'experiment'") == [(1,)]
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, True), (2, False)]
        assert rows[0][2].startswith("USER-EDITED SYSTEM: ")
    finally:
        await db.drop()


@pytest.mark.db
async def test_0011_never_overwrites_a_user_created_experiment_row(settings: Settings) -> None:
    """Scenario (c): the user already created their own ``experiment`` row before 0011 runs —
    upgrade leaves it alone, downgrade leaves it alone."""
    db = _ThrowawayDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0010")
        await db.execute(
            "INSERT INTO paper_types (key, name, description, summary_schema, "
            "summary_instructions, secondary_fields, active, version) VALUES ("
            "'experiment', 'My experiment', 'user-created experiment type', "
            "'{\"type\": \"object\"}'::jsonb, 'user instructions', ARRAY[]::text[], true, 1)"
        )

        await db.alembic("upgrade", "head")
        rows = await db.sql(
            "SELECT name, description, version FROM paper_types WHERE key = 'experiment'"
        )
        assert rows == [("My experiment", "user-created experiment type", 1)]
        assert await db.sql("SELECT count(*) FROM paper_types") == [(7,)]
        # the active template was still the pristine v1, so v2 got activated here
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, False), (2, True)]

        await db.alembic("downgrade", "0010")
        # the user's experiment row is not the shipped one: left untouched
        rows = await db.sql(
            "SELECT name, description, version FROM paper_types WHERE key = 'experiment'"
        )
        assert rows == [("My experiment", "user-created experiment type", 1)]
        rows = await _classify_type_rows(db)
        assert [(r[0], r[1]) for r in rows] == [(1, True)]
        assert rows[0][2] == CLASSIFY_TYPE_SYSTEM
    finally:
        await db.drop()
