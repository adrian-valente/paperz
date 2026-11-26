import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.db
async def test_extensions_installed(db_session: AsyncSession) -> None:
    result = await db_session.execute(text("SELECT extname FROM pg_extension"))
    assert {"vector", "pg_trgm"} <= set(result.scalars())


@pytest.mark.db
async def test_trigram_similarity_available(db_session: AsyncSession) -> None:
    result = await db_session.execute(text("SELECT similarity('graph networks', 'graph network')"))
    assert result.scalar_one() > 0.5
