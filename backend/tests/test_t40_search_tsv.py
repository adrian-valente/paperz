"""T40 (sprint 4): ``papers.search_tsv`` and its database triggers (migration 0016, design §7).

Each test runs inside the ``db_session`` fixture's transaction, rolled back after the test, so
nothing persists. The triggers were created by the migration on the worktree's test database.

Weights are asserted on the tsvector's text form (``'lexeme':1A``), which is the ``setweight``
output; ``ts_rank`` over it confirms the weights are usable for ranking.
"""

import re
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName
from paperz.models.analysis import Summary
from paperz.models.papers import Artifact, Author, Paper, PaperAuthor
from paperz.models.users import User

pytestmark = pytest.mark.db


def _weights(tsv: str, lexeme: str) -> set[str]:
    """The weight letters of a lexeme in a tsvector's text form (``'lex':1A,3B``)."""
    match = re.search(rf"'{re.escape(lexeme)}':([0-9A-D, ]+)", tsv)
    assert match is not None, f"{lexeme!r} not in {tsv}"
    return set(re.findall(r"[A-D]", match.group(1)))


async def _make_user(db_session: AsyncSession) -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        password_hash="argon2id$placeholder",
        name="Alice",
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def _make_paper(db_session: AsyncSession, title: str, abstract: str | None) -> Paper:
    paper = Paper(
        id=uuid.uuid4(),
        title=title,
        abstract=abstract,
        status=PaperStatus.READY,
    )
    db_session.add(paper)
    await db_session.flush()
    return paper


async def _fire_deferred(db_session: AsyncSession) -> None:
    """Fire the deferred ``summaries`` constraint trigger now (tests run in a rolled-back
    transaction, so it would otherwise only fire at a COMMIT that never happens)."""
    await db_session.execute(text("SET CONSTRAINTS trg_summaries_search_tsv IMMEDIATE"))


async def _search_tsv(db_session: AsyncSession, paper_id: uuid.UUID) -> str:
    return str(
        (
            await db_session.execute(
                text("SELECT search_tsv FROM papers WHERE id = :id"), {"id": paper_id}
            )
        ).scalar_one()
    )


async def _add_author(
    db_session: AsyncSession, paper_id: uuid.UUID, name: str, position: int = 0
) -> Author:
    author = Author(id=uuid.uuid4(), name=name)
    db_session.add(author)
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=paper_id, author_id=author.id, position=position))
    await db_session.flush()
    return author


async def _add_summary(
    db_session: AsyncSession,
    paper_id: uuid.UUID,
    version: int,
    tldr: str | None,
    contributions: object,
) -> Summary:
    type_id = (
        await db_session.execute(
            text("SELECT id FROM paper_types WHERE active ORDER BY key LIMIT 1")
        )
    ).scalar_one()
    summary = Summary(
        id=uuid.uuid4(),
        paper_id=paper_id,
        version=version,
        primary_type_id=type_id,
        content={"contributions": contributions},
        tldr=tldr,
    )
    db_session.add(summary)
    await db_session.flush()
    return summary


@pytest.mark.db
async def test_insert_sets_search_tsv_with_title_a_abstract_c(db_session: AsyncSession) -> None:
    paper = await _make_paper(
        db_session, "Attention Is All You Need", "We propose the Transformer."
    )
    tsv = await _search_tsv(db_session, paper.id)
    assert _weights(tsv, "attent") == {"A"}  # title, weight A
    assert _weights(tsv, "need") == {"A"}
    assert _weights(tsv, "propos") == {"C"}  # abstract, weight C
    assert _weights(tsv, "transform") == {"C"}


@pytest.mark.db
async def test_title_update_refreshes_search_tsv(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session, "Attention Is All You Need", None)
    await db_session.execute(
        text("UPDATE papers SET title = 'Attention Is All You Really Need' WHERE id = :id"),
        {"id": paper.id},
    )
    tsv = await _search_tsv(db_session, paper.id)
    assert _weights(tsv, "realli") == {"A"}


@pytest.mark.db
async def test_abstract_update_and_unrelated_update(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session, "Some Title", None)
    await db_session.execute(
        text("UPDATE papers SET abstract = 'Brand new abstract.' WHERE id = :id"),
        {"id": paper.id},
    )
    assert "'brand':" in await _search_tsv(db_session, paper.id)
    # An update of an unrelated column does not fire the trigger, but must not corrupt anything.
    before = await _search_tsv(db_session, paper.id)
    await db_session.execute(
        text("UPDATE papers SET venue = 'Nature' WHERE id = :id"), {"id": paper.id}
    )
    assert await _search_tsv(db_session, paper.id) == before


@pytest.mark.db
async def test_author_add_rename_remove(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session, "Graph Networks", None)
    author = await _add_author(db_session, paper.id, "Ashish Vaswani")
    tsv = await _search_tsv(db_session, paper.id)
    assert _weights(tsv, "vaswani") == {"B"}  # authors, weight B
    # Rename: the papers trigger on authors refreshes.
    await db_session.execute(
        text("UPDATE authors SET name = 'A. Vaswani' WHERE id = :id"), {"id": author.id}
    )
    tsv = await _search_tsv(db_session, paper.id)
    assert "'ashish'" not in tsv and "'vaswani'" in tsv
    # Remove the link: the paper_authors DELETE statement trigger refreshes.
    await db_session.execute(
        text("DELETE FROM paper_authors WHERE paper_id = :id"), {"id": paper.id}
    )
    assert "'vaswani'" not in await _search_tsv(db_session, paper.id)


@pytest.mark.db
async def test_batch_paper_authors_insert_refreshes_once_per_statement(
    db_session: AsyncSession,
) -> None:
    paper = await _make_paper(db_session, "Batch Paper", None)
    await db_session.execute(
        text(
            "INSERT INTO authors (id, name) "
            "SELECT gen_random_uuid(), 'Batch Author ' || g FROM generate_series(1, 100) g"
        )
    )
    await db_session.execute(
        text(
            "INSERT INTO paper_authors (paper_id, author_id, position) "
            "SELECT :pid, id, 0 FROM authors WHERE name LIKE 'Batch Author %'"
        ),
        {"pid": paper.id},
    )
    tsv = await _search_tsv(db_session, paper.id)
    # "Batch Paper" (title) + 100 "Batch Author N" names: both lexemes carry A and B.
    assert _weights(tsv, "batch") == {"A", "B"}
    assert _weights(tsv, "author") == {"B"}


@pytest.mark.db
async def test_summary_version_tldr_and_contributions(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session, "Paper", None)
    await _add_summary(db_session, paper.id, 1, "A new architecture.", ["self-attention only"])
    await _fire_deferred(db_session)
    tsv = await _search_tsv(db_session, paper.id)
    # tldr weight B, contributions weight C.
    assert _weights(tsv, "architectur") == {"B"}
    assert _weights(tsv, "self-attent") == {"C"}
    # A higher version replaces the current one.
    await _add_summary(db_session, paper.id, 2, "A better architecture.", ["big results"])
    await _fire_deferred(db_session)
    tsv = await _search_tsv(db_session, paper.id)
    assert "'better':" in tsv and "'architectur':" in tsv
    assert "'self-attent'" not in tsv and "'big':" in tsv
    # Deleting the current version falls back to the previous one.
    await db_session.execute(
        text("DELETE FROM summaries WHERE paper_id = :id AND version = 2"), {"id": paper.id}
    )
    await _fire_deferred(db_session)
    tsv = await _search_tsv(db_session, paper.id)
    assert "'self-attent':" in tsv and "'big'" not in tsv
    # Updating the remaining row refreshes too.
    await db_session.execute(
        text("UPDATE summaries SET tldr = 'A revised tldr.' WHERE paper_id = :id AND version = 1"),
        {"id": paper.id},
    )
    await _fire_deferred(db_session)
    tsv = await _search_tsv(db_session, paper.id)
    assert "'revis':" in tsv and "'new':" not in tsv


@pytest.mark.db
async def test_contributions_of_other_shapes_are_tolerated(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session, "Paper", None)
    for contributions in ("a plain string", 42, {"nested": "object"}, None, ["ok", 7]):
        await db_session.execute(
            text("DELETE FROM summaries WHERE paper_id = :id"), {"id": paper.id}
        )
        await _add_summary(db_session, paper.id, 1, "tldr words here", contributions)
        await _fire_deferred(db_session)
        tsv = await _search_tsv(db_session, paper.id)
        assert "'tldr':" in tsv  # no error, tldr still indexed
        if contributions == ["ok", 7]:
            assert "'ok':" in tsv


@pytest.mark.db
async def test_weights_usable_by_ts_rank(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session, "Deep Graph Learning", "We study graph neural nets.")
    await _add_author(db_session, paper.id, "Key Author")
    rank = (
        await db_session.execute(
            text(
                "SELECT ts_rank(search_tsv, to_tsquery('english', 'graph')) "
                "FROM papers WHERE id = :id"
            ),
            {"id": paper.id},
        )
    ).scalar_one()
    assert rank > 0
    # The title lexeme carries weight A: ranking 'deep' (title only) beats a C-only match.
    rank_title = (
        await db_session.execute(
            text(
                "SELECT ts_rank(search_tsv, to_tsquery('english', 'deep')) "
                "FROM papers WHERE id = :id"
            ),
            {"id": paper.id},
        )
    ).scalar_one()
    rank_abstract = (
        await db_session.execute(
            text(
                "SELECT ts_rank(search_tsv, to_tsquery('english', 'neural')) "
                "FROM papers WHERE id = :id"
            ),
            {"id": paper.id},
        )
    ).scalar_one()
    assert rank_title > rank_abstract


@pytest.mark.db
async def test_refresh_does_not_recurse(db_session: AsyncSession) -> None:
    """The statement triggers' UPDATE sets only ``search_tsv``; the papers trigger is
    ``UPDATE OF title, abstract``, so it must not re-fire (a recursion would error or loop)."""
    paper = await _make_paper(db_session, "Recursion Check", None)
    await _add_author(db_session, paper.id, "Ada Lovelace")
    tsv = await _search_tsv(db_session, paper.id)
    assert "'ada':" in tsv and "'lovelac':" in tsv
    # Directly writing search_tsv (what the refresh does) is allowed and stable.
    await db_session.execute(
        text("UPDATE papers SET search_tsv = search_tsv WHERE id = :id"), {"id": paper.id}
    )
    assert await _search_tsv(db_session, paper.id) == tsv


@pytest.mark.db
async def test_artifact_insert_does_not_touch_search_tsv(db_session: AsyncSession) -> None:
    """Only papers / paper_authors / authors / summaries feed the index; other writes are no-ops."""
    paper = await _make_paper(db_session, "Stable Title", None)
    before = await _search_tsv(db_session, paper.id)
    db_session.add(
        Artifact(
            id=uuid.uuid4(),
            paper_id=paper.id,
            kind=ArtifactKind.PDF,
            storage_key="pdf/abc",
            mime="application/pdf",
            source=SourceName.UPLOAD,
        )
    )
    await db_session.flush()
    assert await _search_tsv(db_session, paper.id) == before


@pytest.mark.db
async def test_summaries_refresh_is_deferred_to_commit(db_session: AsyncSession) -> None:
    """The ``summaries`` trigger is a deferred constraint trigger: the refresh must NOT run at
    statement end (the analyze step inserts the summary mid-transaction and must not write-lock
    the ``papers`` row while later sub-steps make LLM calls — the review_T21 invariant), only at
    COMMIT (or an explicit ``SET CONSTRAINTS ... IMMEDIATE``)."""
    paper = await _make_paper(db_session, "Deferred Check", None)
    before = await _search_tsv(db_session, paper.id)
    await _add_summary(db_session, paper.id, 1, "A tldr.", ["a contribution"])
    # Not yet refreshed: the trigger is pending.
    assert await _search_tsv(db_session, paper.id) == before
    await _fire_deferred(db_session)
    tsv = await _search_tsv(db_session, paper.id)
    assert _weights(tsv, "tldr") == {"B"} and _weights(tsv, "contribut") == {"C"}
