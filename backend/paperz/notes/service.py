"""Human notes on papers (design §4.6 ``user_paper_state.note_md``): the "Human notes" on the
paper page — as opposed to the LLM's analysis, a note is private to its author.

Semantics implemented here:

- **Storage.** The existing ``user_paper_state`` table, one row per (user, paper); no
  migration. ``GET /papers/{id}/notes`` reads the caller's row only; ``PUT`` upserts it. A
  whitespace-only ``note_md`` clears the note (stored as ``NULL``).
- **Other fields untouched.** ``starred`` and ``read_status`` are never written here: a new row
  gets the column defaults (``false`` / ``unread``), an existing row keeps its values.
  ``updated_at`` is refreshed on every save (set explicitly so a save that rewrites the same
  text still counts).
- **Privacy.** Every function takes the caller's user id and only ever touches that user's row;
  another user's note is neither returned nor modified.
- **Errors.** Raised as :class:`NotesError`, which the API layer translates into the documented
  HTTP answer (404 for an unknown paper, 409 ``not_in_library`` for a reference — the write
  guard of the library model: notes are a library-paper write). Functions run in the caller's
  transaction and never commit — the API routes commit.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from paperz.models.papers import Paper
from paperz.models.users import UserPaperState
from paperz.schemas.papers import PaperNote, PaperNoteUpdate

__all__ = [
    "NotesError",
    "get_note",
    "upsert_note",
]


class NotesError(Exception):
    """A domain error the API layer translates into its documented HTTP answer."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _not_found() -> NotesError:
    return NotesError(404, "paper not found")


def _not_in_library() -> NotesError:
    return NotesError(409, "not_in_library")


async def _paper_or_404(session: AsyncSession, paper_id: UUID) -> Paper:
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise _not_found()
    return paper


def _note_out(row: UserPaperState | None) -> PaperNote:
    if row is None:
        return PaperNote(note_md=None, updated_at=None)
    return PaperNote(note_md=row.note_md, updated_at=row.updated_at)


async def get_note(session: AsyncSession, paper_id: UUID, user_id: UUID) -> PaperNote:
    """The caller's note on the paper: ``{note_md, updated_at}``, both ``None`` when the caller
    has no row yet. 404 for an unknown paper. Never returns another user's note."""
    await _paper_or_404(session, paper_id)
    row = await session.get(UserPaperState, (user_id, paper_id))
    return _note_out(row)


async def upsert_note(
    session: AsyncSession, paper_id: UUID, user_id: UUID, body: PaperNoteUpdate
) -> PaperNote:
    """Save the caller's note on the paper (upsert of their ``user_paper_state`` row).
    ``starred`` / ``read_status`` are left untouched (defaulted when the row is created); a
    whitespace-only ``note_md`` clears the note (``NULL``). 404 for an unknown paper, 409
    ``not_in_library`` for a reference (notes are never written on one); the schema
    already rejected a note above ``MAX_NOTE_MD_CHARS`` with 422."""
    paper = await _paper_or_404(session, paper_id)
    if not paper.in_library:
        raise _not_in_library()
    note_md = body.note_md.strip() or None
    row = await session.get(UserPaperState, (user_id, paper_id))
    if row is None:
        row = UserPaperState(user_id=user_id, paper_id=paper_id, note_md=note_md)
        session.add(row)
    else:
        row.note_md = note_md
    # Set explicitly (the column's ``onupdate`` only fires when an UPDATE is emitted, and a
    # save that rewrites the same text must still count as saved).
    row.updated_at = datetime.now(UTC)
    await session.flush()
    await session.refresh(row)
    return _note_out(row)
