"""Procrastinate plumbing for the review engine (design §6.7 "Other work", §6.8;
planning/2026-11-30-sprint-3.md T34, R2).

Two processes touch the ``maintenance`` Procrastinate lane for review builds:

- the **worker** (``paperz.worker``) registers and runs the :data:`REVIEW_BUILD_TASK` (one manual
  "create/update/rebuild" job, deferred by the API) — review pages are built **only on explicit
  request** (R2: no periodic nightly tick anymore);
- the **API** (``POST /labels/{label_id}/review/rebuild``) only *defers* a
  :data:`REVIEW_BUILD_TASK` job through :class:`PgReviewJobDeferrer` — the job row lives in
  Postgres, so the worker picks it up like any other maintenance job.

This module owns the small shared pieces both need — the Procrastinate schema name, the DSN
conversion (the connector speaks psycopg, not asyncpg) and the task name — so
:mod:`paperz.worker` imports them from here (and re-exports ``procrastinate_dsn`` for the
existing worker tests) instead of the review modules importing the worker (which would be a
circular import: the worker imports the review engine).
"""

from typing import Protocol
from uuid import UUID

from procrastinate import App
from procrastinate.psycopg_connector import PsycopgConnector
from psycopg import conninfo as psycopg_conninfo

from paperz.contracts.labels import ReviewBuildMode
from paperz.core.settings import Settings
from paperz.queue.registry import MAINTENANCE_QUEUE

__all__ = [
    "PROCRASTINATE_SCHEMA",
    "REVIEW_BUILD_TASK",
    "PgReviewJobDeferrer",
    "ReviewJobDeferrer",
    "procrastinate_dsn",
]

#: Postgres schema holding Procrastinate's own tables (migration 0005). Its bundled SQL uses
#: unqualified names, so every Procrastinate connection must run with this search_path.
PROCRASTINATE_SCHEMA = "procrastinate"

#: Procrastinate task name of one manual review build (the label page's create/update/rebuild
#: button; deferred by the API).
REVIEW_BUILD_TASK = "review-build"


def procrastinate_dsn(database_url: str) -> str:
    """The Procrastinate connector speaks psycopg, not asyncpg: same database, plain DSN, plus
    the search_path pointing at Procrastinate's own schema (see migration 0005)."""
    if database_url.startswith("postgresql+asyncpg://"):
        database_url = "postgresql://" + database_url[len("postgresql+asyncpg://") :]
    return psycopg_conninfo.make_conninfo(
        database_url, options=f"-csearch_path={PROCRASTINATE_SCHEMA},public"
    )


class ReviewJobDeferrer(Protocol):
    """Anything that can defer a review-build job on the maintenance queue (the API route's
    dependency; :class:`PgReviewJobDeferrer` is the production implementation, tests use a
    fake)."""

    async def defer_review_build(
        self, *, run_id: UUID, label_id: UUID, mode: ReviewBuildMode
    ) -> None: ...


class PgReviewJobDeferrer:
    """Defers review-build jobs on the ``maintenance`` queue from the API process.

    The API process has no Procrastinate worker; deferring only inserts a
    ``procrastinate_jobs`` row, so a lazily opened :class:`procrastinate.App` over the same
    database is enough — the worker's maintenance lane executes the job. The app is opened once
    and reused (the API route caches the deferrer on ``app.state`` via its dependency).
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._app: App | None = None

    async def _ensure_app(self) -> App:
        if self._app is None:
            self._app = App(
                connector=PsycopgConnector(conninfo=procrastinate_dsn(self._settings.database_url))
            )
            await self._app.open_async()
        return self._app

    async def defer_review_build(
        self, *, run_id: UUID, label_id: UUID, mode: ReviewBuildMode
    ) -> None:
        """Defer one :data:`REVIEW_BUILD_TASK` job (``run_id`` is the ``review_build_runs`` row
        the API route created in the same request; the worker's task re-creates it defensively if
        the API transaction lost the race)."""
        app = await self._ensure_app()
        await app.configure_task(name=REVIEW_BUILD_TASK, queue=MAINTENANCE_QUEUE).defer_async(
            run_id=str(run_id), label_id=str(label_id), mode=mode.value
        )

    async def aclose(self) -> None:
        if self._app is not None:
            await self._app.close_async()
            self._app = None
