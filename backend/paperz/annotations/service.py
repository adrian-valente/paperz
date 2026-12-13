"""Annotations service: CRUD, permissions, grouping and events for PDF highlights (design §4.6,
§9.3).

All functions run in the caller's transaction and never commit — the API routes commit, so the
``paperz_events`` NOTIFY payloads of published :class:`~paperz.contracts.events.AnnotationChanged`
events are delivered on commit. Errors are raised as :class:`AnnotationsError`, which the API
layer translates into the documented HTTP answers.

Semantics implemented here (binding):

- **Current PDF.** The paper's stored PDF the reader opens, picked exactly like the parse step
  picks the PDF it parses (:func:`paperz.pipeline.steps.parse.select_pdf_artifact`): among the
  paper's ``kind = pdf`` artifacts with a ``storage_key``, non-preprint sources first, then the
  most recently added. ``GET /papers/{id}/annotations`` groups the paper's annotations into
  ``current`` (that PDF — drawn in the reader) and ``other_pdfs`` (replaced PDFs, listed with
  quote + page but not drawn). A replaced PDF keeps its artifact and therefore its annotations.
- **Page count.** ``ReaderInfo.page_count`` is filled when it is known without reading the PDF
  blob: the max ``page_to`` of the paper's parsed chunks and sections. ``None`` until parsed.
- **Permissions.** Every signed-in user reads all annotations of a paper (team-visible) and
  creates annotations; only the author edits (403 otherwise); the author or an admin deletes.
  ``AnnotationOut.can_edit`` / ``can_delete`` reflect the caller.
- **Create validation.** ``artifact_id`` must be a stored PDF (``kind = pdf`` with a
  ``storage_key``) of *this* paper (422 otherwise); ``page >= 1`` and, when the page count is
  known, ``page <= page_count``. Geometry and length limits come from the frozen contract
  (``NormalizedRect``, ``MAX_RECTS``, ``MAX_QUOTE_CHARS``, ``MAX_NOTE_CHARS``), enforced by the
  request schema before the service runs. The color defaults to yellow.
- **Update.** Only ``note_md`` and ``color`` change; an explicit ``null`` for ``note_md`` clears
  the note (distinguished with ``model_fields_set``); rects/quote/page are immutable — delete and
  recreate them. ``updated_at`` changes on update.
- **Events.** :class:`AnnotationChanged` ``{paper_id, annotation_id, action}`` on create, update
  and delete.
- **Ordering.** ``current`` and ``other_pdfs`` are sorted by page, then by the top of the first
  rect (``y0``), then ``created_at``.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.annotations import AnnotationAction, NormalizedRect
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import ArtifactKind
from paperz.contracts.events import AnnotationChanged
from paperz.contracts.pipeline import EventPublisher
from paperz.models.analysis import Chunk, PaperSection
from paperz.models.annotations import Annotation
from paperz.models.papers import Artifact, Paper
from paperz.models.users import User
from paperz.pipeline.steps.parse import select_pdf_artifact
from paperz.schemas.annotations import (
    AnnotationCreate,
    AnnotationOut,
    AnnotationUpdate,
    AuthorRef,
    PaperAnnotationsResponse,
)
from paperz.schemas.papers import ReaderInfo

__all__ = [
    "AnnotationsError",
    "annotation_count",
    "create_annotation",
    "current_pdf_artifact",
    "delete_annotation",
    "known_page_count",
    "list_annotations",
    "reader_info",
    "update_annotation",
]


class AnnotationsError(Exception):
    """A domain error the API layer translates into its documented HTTP answer."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _not_found(detail: str) -> AnnotationsError:
    return AnnotationsError(404, detail)


def _forbidden(detail: str) -> AnnotationsError:
    return AnnotationsError(403, detail)


def _invalid(detail: str) -> AnnotationsError:
    return AnnotationsError(422, detail)


def _not_in_library() -> AnnotationsError:
    return AnnotationsError(409, "not_in_library")


async def current_pdf_artifact(session: AsyncSession, paper_id: UUID) -> Artifact | None:
    """The paper's current PDF (the one the reader opens), or ``None`` when it has no stored
    PDF. The same rule the parse step uses to pick the PDF it parses — do not re-implement it
    here."""
    return await select_pdf_artifact(session, paper_id)


async def known_page_count(session: AsyncSession, paper_id: UUID) -> int | None:
    """Pages of the paper's current PDF when known without reading the blob: the max ``page_to``
    over the paper's parsed chunks and sections (both written by the parse step). ``None`` when
    the paper was never parsed."""
    chunk_max = (
        await session.execute(select(func.max(Chunk.page_to)).where(Chunk.paper_id == paper_id))
    ).scalar_one()
    section_max = (
        await session.execute(
            select(func.max(PaperSection.page_to)).where(PaperSection.paper_id == paper_id)
        )
    ).scalar_one()
    known = [value for value in (chunk_max, section_max) if value is not None]
    return max(known) if known else None


async def annotation_count(session: AsyncSession, paper_id: UUID) -> int:
    """How many annotations the paper has across all its PDFs (``PaperDetail.annotation_count``)."""
    return int(
        (
            await session.execute(
                select(func.count()).select_from(Annotation).where(Annotation.paper_id == paper_id)
            )
        ).scalar_one()
    )


async def reader_info(session: AsyncSession, paper_id: UUID) -> ReaderInfo | None:
    """``PaperDetail.reader``: the stored PDF the reader opens, with its page count when known.
    ``None`` when the paper has no stored PDF. Never reads the blob."""
    artifact = await current_pdf_artifact(session, paper_id)
    if artifact is None:
        return None
    return ReaderInfo(
        artifact_id=artifact.id,
        mime=artifact.mime,
        page_count=await known_page_count(session, paper_id),
    )


def _annotation_out(row: Annotation, author: User, caller: AuthenticatedUser) -> AnnotationOut:
    return AnnotationOut(
        id=row.id,
        paper_id=row.paper_id,
        artifact_id=row.artifact_id,
        page=row.page,
        rects=[NormalizedRect.model_validate(rect) for rect in row.rects],
        quote=row.quote,
        note_md=row.note_md,
        color=row.color,
        author=AuthorRef(id=author.id, name=author.name),
        created_at=row.created_at,
        updated_at=row.updated_at,
        can_edit=row.user_id == caller.id,
        can_delete=row.user_id == caller.id or caller.is_admin,
    )


def _sort_key(out: AnnotationOut) -> tuple[int, float, datetime, UUID]:
    """Page, then the top of the first rect (``y0``), then ``created_at`` (``id`` keeps the order
    total for identical timestamps)."""
    first_y0 = out.rects[0].y0 if out.rects else 0.0
    return (out.page, first_y0, out.created_at, out.id)


async def _require_library_paper(session: AsyncSession, paper_id: UUID) -> Paper:
    """Load the paper and enforce the library guard: 404 when unknown, 409 ``not_in_library``
    when it is a reference."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise _not_found("paper not found")
    if not paper.in_library:
        raise _not_in_library()
    return paper


async def _load_with_author(
    session: AsyncSession, annotation_id: UUID
) -> tuple[Annotation, User] | None:
    row = (
        await session.execute(
            select(Annotation, User)
            .join(User, User.id == Annotation.user_id)
            .where(Annotation.id == annotation_id)
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1]


async def list_annotations(
    session: AsyncSession, paper_id: UUID, caller: AuthenticatedUser
) -> PaperAnnotationsResponse:
    """The paper's annotations, grouped into the current PDF's (``current``) and the replaced
    PDFs' (``other_pdfs``). Any signed-in user may read them (team-visible). 404 for an unknown
    paper."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise _not_found("paper not found")
    current = await current_pdf_artifact(session, paper_id)
    current_id = current.id if current is not None else None
    rows = (
        await session.execute(
            select(Annotation, User)
            .join(User, User.id == Annotation.user_id)
            .where(Annotation.paper_id == paper_id)
        )
    ).all()
    outs = sorted((_annotation_out(row, author, caller) for row, author in rows), key=_sort_key)
    return PaperAnnotationsResponse(
        current_artifact_id=current_id,
        current=[out for out in outs if out.artifact_id == current_id],
        other_pdfs=[out for out in outs if out.artifact_id != current_id],
    )


async def create_annotation(
    session: AsyncSession,
    paper_id: UUID,
    body: AnnotationCreate,
    caller: AuthenticatedUser,
    *,
    publish: EventPublisher,
) -> AnnotationOut:
    """Create a highlight (optionally with note and color) on one page of one of the paper's
    stored PDFs; the caller becomes its author. 404 for an unknown paper, 409 ``not_in_library``
    for a reference, 422 when ``artifact_id`` is not a stored PDF of this paper or ``page`` is
    beyond the known page count. Publishes ``AnnotationChanged(action=created)``."""
    await _require_library_paper(session, paper_id)
    artifact = await session.get(Artifact, body.artifact_id)
    if (
        artifact is None
        or artifact.paper_id != paper_id
        or artifact.kind != ArtifactKind.PDF
        or artifact.storage_key is None
    ):
        raise _invalid("artifact_id is not a stored PDF of this paper")
    page_count = await known_page_count(session, paper_id)
    if page_count is not None and body.page > page_count:
        raise _invalid(f"page {body.page} is beyond the paper's {page_count} known pages")
    row = Annotation(
        paper_id=paper_id,
        artifact_id=artifact.id,
        user_id=caller.id,
        page=body.page,
        rects=[rect.model_dump() for rect in body.rects],
        quote=body.quote,
        note_md=body.note_md,
        color=body.color,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    author = await session.get(User, caller.id)
    assert author is not None  # the caller is authenticated, so the row exists (FK)
    await publish(
        AnnotationChanged(paper_id=paper_id, annotation_id=row.id, action=AnnotationAction.CREATED)
    )
    return _annotation_out(row, author, caller)


async def update_annotation(
    session: AsyncSession,
    annotation_id: UUID,
    body: AnnotationUpdate,
    caller: AuthenticatedUser,
    *,
    publish: EventPublisher,
) -> AnnotationOut:
    """Edit an annotation's ``note_md``/``color`` — only its author may (403 otherwise). An
    explicit ``null`` for ``note_md`` clears the note; absent fields stay unchanged
    (``model_fields_set``); rects/quote/page are immutable. 404 for an unknown annotation, 409
    ``not_in_library`` when its paper is a reference. Publishes
    ``AnnotationChanged(action=updated)``."""
    loaded = await _load_with_author(session, annotation_id)
    if loaded is None:
        raise _not_found("annotation not found")
    row, author = loaded
    await _require_library_paper(session, row.paper_id)
    if row.user_id != caller.id:
        raise _forbidden("only the annotation's author may edit it")
    fields = body.model_fields_set
    if "note_md" in fields:
        row.note_md = body.note_md
    if "color" in fields and body.color is not None:
        row.color = body.color
    await session.flush()
    await session.refresh(row)
    await publish(
        AnnotationChanged(
            paper_id=row.paper_id, annotation_id=row.id, action=AnnotationAction.UPDATED
        )
    )
    return _annotation_out(row, author, caller)


async def delete_annotation(
    session: AsyncSession,
    annotation_id: UUID,
    caller: AuthenticatedUser,
    *,
    publish: EventPublisher,
) -> None:
    """Delete an annotation — its author or an admin may (403 otherwise). 404 for an unknown
    annotation, 409 ``not_in_library`` when its paper is a reference. Publishes
    ``AnnotationChanged(action=deleted)``."""
    loaded = await _load_with_author(session, annotation_id)
    if loaded is None:
        raise _not_found("annotation not found")
    row, _author = loaded
    await _require_library_paper(session, row.paper_id)
    if row.user_id != caller.id and not caller.is_admin:
        raise _forbidden("only the annotation's author or an admin may delete it")
    paper_id = row.paper_id
    await session.delete(row)
    await session.flush()
    await publish(
        AnnotationChanged(
            paper_id=paper_id, annotation_id=annotation_id, action=AnnotationAction.DELETED
        )
    )
