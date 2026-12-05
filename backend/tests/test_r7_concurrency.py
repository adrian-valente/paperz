"""R7 regression test for the 2026-12-05 live hang: adding ``arXiv:2612.04257`` blocked for
minutes on ``uq_papers_citation_key`` because the add path assigned a placeholder key while the
worker's long parse transaction held uncommitted keys.

With R7, a paper added by identifier has no metadata, so ``upsert_paper`` leaves
``citation_key`` NULL and never writes the citation-key unique index: the add completes
promptly even while another connection holds an uncommitted key. The test runs the add-path
upsert on a connection with a short ``lock_timeout`` / ``statement_timeout``, so any wait on
the other transaction's key would fail the test instead of hanging.
"""

import asyncio
import time

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import PaperStatus, SourceName
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.core.settings import Settings
from paperz.models.papers import Paper
from paperz.pipeline.upsert import upsert_paper

#: Short enough that a blocked statement fails fast, long enough for a prompt local write.
_LOCK_TIMEOUT_MS = 1500


@pytest.mark.db
async def test_add_path_never_waits_on_another_transactions_citation_key(
    settings: Settings,
) -> None:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn_a:
            await conn_a.begin()
            session_a = AsyncSession(bind=conn_a, join_transaction_mode="create_savepoint")
            # Connection A (the worker's long transaction) holds an uncommitted citation key —
            # the exact key the old add path computed for an untitled paper and then blocked on.
            session_a.add(
                Paper(
                    arxiv_id="1111.11111",
                    citation_key="anonndpaper",
                    status=PaperStatus.QUEUED,
                )
            )
            await session_a.flush()

            async with engine.connect() as conn_b:
                await conn_b.begin()
                await conn_b.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT_MS}ms'"))
                await conn_b.execute(text(f"SET LOCAL statement_timeout = '{_LOCK_TIMEOUT_MS}ms'"))
                session_b = AsyncSession(bind=conn_b, join_transaction_mode="create_savepoint")

                # The add path: identifier only, no metadata — must complete promptly.
                started = time.monotonic()
                result = await asyncio.wait_for(
                    upsert_paper(
                        session_b,
                        SourcePaper(
                            source=SourceName.HUMAN, ids=ExternalIds(arxiv_id="2612.04257")
                        ),
                    ),
                    timeout=10,
                )
                elapsed = time.monotonic() - started
                assert result.created is True
                assert result.paper.citation_key is None  # NULL: no index write, no waiting
                assert elapsed < 5, f"add-path upsert took {elapsed:.1f}s (lock wait?)"

                # Control: a metadata-bearing upsert (the worker path) still gets a real key
                # promptly when its base does not collide with the uncommitted one.
                started = time.monotonic()
                worker = await asyncio.wait_for(
                    upsert_paper(
                        session_b,
                        SourcePaper(
                            source=SourceName.ARXIV,
                            ids=ExternalIds(doi="10.9999/control"),
                            title="Freehand Tracking",
                            authors=[SourceAuthor(name="Ada Lovelace")],
                            year=2026,
                        ),
                    ),
                    timeout=10,
                )
                assert time.monotonic() - started < 5
                assert worker.paper.citation_key == "lovelace2026freehand"

                await conn_b.rollback()
            await conn_a.rollback()
    finally:
        await engine.dispose()
