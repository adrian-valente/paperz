"""Tests for ``GET /api/v1/files/{artifact_id}`` (design §11/§13): the route requires
``paperz.auth.deps.CurrentUser`` (401 without it), streams the stored blob with the artifact's
content type and a ``Content-Disposition`` filename built from the paper's citation key, and is
404 for unknown artifacts, artifacts without a stored blob, and blobs missing from the store.

The app is built with a temp ``blob_dir``; ``current_user`` is overridden, and the 401 test
uses the un-overridden app.
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, SourceName, UserRole
from paperz.core.blobstore import LocalBlobStore
from paperz.core.db import get_session
from paperz.core.settings import Settings
from paperz.main import create_app
from paperz.models.papers import Artifact, Paper

PDF_BYTES = b"%PDF-1.4\n" + b"% stored blob body for the download test\n" * 1024

USER = AuthenticatedUser(
    id=uuid.uuid4(), email="reader@example.com", name="Reader", role=UserRole.MEMBER, via="token"
)


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[FastAPI]:
    application = create_app(Settings(env="test", blob_dir=tmp_path / "blobs"))
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture
def authed(app: FastAPI) -> Iterator[None]:
    app.dependency_overrides[current_user] = lambda: USER
    yield
    app.dependency_overrides.pop(current_user, None)


@pytest.fixture
async def db(app: FastAPI) -> AsyncIterator[AsyncSession]:
    """A savepoint-wrapped session the route also uses (via dependency override), rolled back
    after the test."""
    engine = app.state.engine
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(bind=connection, join_transaction_mode="create_savepoint")

        async def override_get_session() -> AsyncIterator[AsyncSession]:
            yield session

        app.dependency_overrides[get_session] = override_get_session
        try:
            yield session
        finally:
            app.dependency_overrides.pop(get_session, None)
            await session.close()
            await transaction.rollback()


async def make_pdf_artifact(
    db: AsyncSession, store: LocalBlobStore, *, citation_key: str | None = "vaswani2017attention"
) -> tuple[Paper, Artifact]:
    blob = await store.put(PDF_BYTES, namespace="pdf", ext="pdf")
    paper = Paper(
        title="Attention Is All You Need",
        citation_key=citation_key,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        in_library=True,  # stored blobs are served for library papers only (L2 guard)
    )
    db.add(paper)
    await db.flush()
    artifact = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.PDF,
        url="https://arxiv.org/pdf/1706.03762",
        storage_key=blob.key,
        sha256=blob.sha256,
        mime="application/pdf",
        source=SourceName.ARXIV,
    )
    db.add(artifact)
    await db.flush()
    return paper, artifact


async def test_download_requires_auth(client: httpx.AsyncClient) -> None:
    """Without the current_user override the route is 401."""
    response = await client.get(f"/api/v1/files/{uuid.uuid4()}")
    assert response.status_code == 401


@pytest.mark.db
async def test_download_streams_blob_with_citation_key_filename(
    app: FastAPI, client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    store = LocalBlobStore(app.state.settings.blob_dir)
    _paper, artifact = await make_pdf_artifact(db, store)
    response = await client.get(f"/api/v1/files/{artifact.id}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        'attachment; filename="vaswani2017attention.pdf"'
    )
    assert response.content == PDF_BYTES


@pytest.mark.db
async def test_download_filename_falls_back_to_paper_id_without_citation_key(
    app: FastAPI, client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    store = LocalBlobStore(app.state.settings.blob_dir)
    paper, artifact = await make_pdf_artifact(db, store, citation_key=None)
    response = await client.get(f"/api/v1/files/{artifact.id}")
    assert response.status_code == 200
    assert response.headers["content-disposition"] == f'attachment; filename="{paper.id}.pdf"'


@pytest.mark.db
async def test_unknown_artifact_is_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.get(f"/api/v1/files/{uuid.uuid4()}")
    assert response.status_code == 404


@pytest.mark.db
async def test_artifact_without_stored_blob_is_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = Paper(
        title="Landing only",
        citation_key="landing2024paper",
        status=PaperStatus.READY,
        in_library=True,
    )
    db.add(paper)
    await db.flush()
    artifact = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.LANDING_URL,
        url="https://doi.org/10.1234/x",
        source=SourceName.CROSSREF,
    )
    db.add(artifact)
    await db.flush()
    response = await client.get(f"/api/v1/files/{artifact.id}")
    assert response.status_code == 404


@pytest.mark.db
async def test_blob_missing_from_store_is_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = Paper(
        title="Ghost blob",
        citation_key="ghost2024paper",
        status=PaperStatus.READY,
        in_library=True,
    )
    db.add(paper)
    await db.flush()
    artifact = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.PDF,
        storage_key="pdf/00/00/" + "0" * 64 + ".pdf",
        sha256="0" * 64,
        mime="application/pdf",
        source=SourceName.ARXIV,
    )
    db.add(artifact)
    await db.flush()
    response = await client.get(f"/api/v1/files/{artifact.id}")
    assert response.status_code == 404
