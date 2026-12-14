"""Alembic environment: async engine, URL from ``PAPERZ_DATABASE_URL``.

The URL must be set explicitly in the environment: alembic refuses to run without it, whatever
the settings default or a ``.env`` file says. The settings default is ``127.0.0.1:5432``, where
the full compose stack's database listens on a maintainer's machine, so a bare
``alembic upgrade head`` once migrated that live database by accident. Every caller passes the
variable: the compose services, the ``make`` targets (``migrate``, ``dev-api``, ``test-backend``),
CI and the migration tests.
"""

import asyncio
import os
from logging.config import fileConfig

from alembic.util import CommandError
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from paperz.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _database_url() -> str:
    """``PAPERZ_DATABASE_URL`` from the process environment; a missing or empty value is an
    error (see the module docstring)."""
    url = os.environ.get("PAPERZ_DATABASE_URL", "").strip()
    if not url:
        raise CommandError(
            "PAPERZ_DATABASE_URL is not set. Alembic never falls back to the default database "
            "URL: use `make migrate` (dev database) or `make test` (this checkout's test "
            "database), or set PAPERZ_DATABASE_URL to the database you mean to migrate."
        )
    return url


config.set_main_option("sqlalchemy.url", _database_url())
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
