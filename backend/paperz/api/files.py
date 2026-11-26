"""File download API (design §11). Owned by T5.

``GET /api/v1/files/{artifact_id}`` streams a stored blob (a PDF in sprint 1) to authenticated
users only (design §13: uploaded paywalled PDFs are shared with the team, never publicly). The
``Content-Disposition`` filename is built from the paper's citation key, e.g.
``vaswani2017attention.pdf``.

Unknown artifacts, artifacts without a stored blob (e.g. a bare landing URL), and blobs missing
from the store are all 404.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import CurrentUser
from paperz.contracts.blobstore import BlobStore
from paperz.core.blobstore import create_blob_store
from paperz.core.db import get_session
from paperz.models.papers import Artifact, Paper

router = APIRouter(tags=["files"])


async def get_blob_store(request: Request) -> BlobStore:
    """The app's blob store, built from ``settings.blob_dir`` and cached on ``app.state``."""
    store: BlobStore | None = getattr(request.app.state, "blob_store", None)
    if store is None:
        store = create_blob_store(request.app.state.settings)
        request.app.state.blob_store = store
    return store


def _download_filename(paper: Paper, artifact: Artifact) -> str:
    """``<citation key>.<ext>``, sanitized for a Content-Disposition header."""
    base = paper.citation_key or str(paper.id)
    base = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in base).strip("._")
    if not base:
        base = "paper"
    key = artifact.storage_key or ""
    ext = key.rsplit(".", 1)[-1] if "." in key else "bin"
    return f"{base}.{ext}"


@router.get("/files/{artifact_id}", response_class=StreamingResponse)
async def download_file(
    artifact_id: UUID,
    _user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    store: Annotated[BlobStore, Depends(get_blob_store)],
) -> StreamingResponse:
    """Stream the artifact's blob. 404 for unknown artifacts, artifacts without a stored blob,
    or a blob missing from the store."""
    artifact = await session.get(Artifact, artifact_id)
    if artifact is None or artifact.storage_key is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    paper = await session.get(Paper, artifact.paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    key = artifact.storage_key
    if not await store.exists(key):
        raise HTTPException(status_code=404, detail="blob not found")
    filename = _download_filename(paper, artifact)
    disposition = f'attachment; filename="{filename}"'
    return StreamingResponse(
        store.stream(key),
        media_type=artifact.mime or "application/octet-stream",
        headers={"Content-Disposition": disposition},
    )
