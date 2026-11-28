"""Tests for ``paperz.pipeline.citation_keys`` (T4b): ``surnameYearFirstword`` keys with
ASCII folding, leading-stopword skipping and ``a``, ``b``, ... suffixes on collision."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.pipeline.citation_keys import (
    assignable_key,
    author_surname,
    base_citation_key,
    ensure_citation_key,
    first_significant_word,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Alice Smith", "smith"),
        ("Smith, Alice", "smith"),
        ("Jean-Pierre Dupont", "dupont"),
        ("Müller, Hans", "muller"),
        ("O'Brien", "obrien"),
        ("  plato  ", "plato"),
        ("", "anon"),
        ("   ", "anon"),
    ],
)
def test_author_surname(name: str, expected: str) -> None:
    assert author_surname(name) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Attention Is All You Need", "attention"),
        ("The Graph of Networks", "graph"),
        ("A Study of Deep Learning", "study"),
        ("On the Origin of Species", "origin"),
        ("The", "paper"),
        ("", "paper"),
        (None, "paper"),
        ("Über alles", "uber"),
    ],
)
def test_first_significant_word(title: str | None, expected: str) -> None:
    assert first_significant_word(title) == expected


@pytest.mark.parametrize(
    ("title", "author", "year", "expected"),
    [
        ("Attention Is All You Need", "Ashish Vaswani", 2017, "vaswani2017attention"),
        ("Graph Neural Networks: A Review", "Zonghan Wu", 2020, "wu2020graph"),
        ("Some Title", None, 2021, "anon2021some"),
        ("Some Title", "Jane Doe", None, "doendsome"),
        (None, "Jane Doe", 2021, "doe2021paper"),
    ],
)
def test_base_citation_key(
    title: str | None, author: str | None, year: int | None, expected: str
) -> None:
    assert base_citation_key(title, author, year) == expected


def test_assignable_key_appends_suffixes() -> None:
    assert assignable_key(set(), "smith2021graph") == "smith2021graph"
    assert assignable_key({"smith2021graph"}, "smith2021graph") == "smith2021grapha"
    assert (
        assignable_key({"smith2021graph", "smith2021grapha", "smith2021graphb"}, "smith2021graph")
        == "smith2021graphc"
    )
    assert (
        assignable_key({"k" + s for s in ["", "a", "b"]}, "k") == "kc"
    )  # skips unrelated keys fine
    # z is exhausted before two-letter suffixes start
    taken = {"k"} | {"k" + chr(ord("a") + i) for i in range(26)}
    assert assignable_key(taken, "k") == "kaa"


@pytest.mark.db
async def test_ensure_citation_key_assigns_and_suffixes(db_session: AsyncSession) -> None:
    author = Author(name="Ashish Vaswani")
    db_session.add(author)
    p1 = Paper(title="Attention Is All You Need", year=2017)
    p2 = Paper(title="attention is all you need", year=2017)
    db_session.add_all([p1, p2])
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=p1.id, author_id=author.id, position=0))
    db_session.add(PaperAuthor(paper_id=p2.id, author_id=author.id, position=0))
    await db_session.flush()

    k1 = await ensure_citation_key(db_session, p1)
    k2 = await ensure_citation_key(db_session, p2)
    assert k1 == "vaswani2017attention"
    assert k2 == "vaswani2017attentiona"
    # Idempotent: asking again returns the stored key.
    assert await ensure_citation_key(db_session, p1) == k1

    ids = (p1.id, p2.id)
    db_session.expire_all()
    # Compare per id, not by row order: ``created_at`` is the transaction timestamp, so p1 and
    # p2 tie on it and ORDER BY created_at alone is non-deterministic (flaky under load).
    keys = dict(
        (
            await db_session.execute(select(Paper.id, Paper.citation_key).where(Paper.id.in_(ids)))
        ).all()
    )
    assert keys == {ids[0]: k1, ids[1]: k2}


@pytest.mark.db
async def test_ensure_citation_key_uses_first_author_only(db_session: AsyncSession) -> None:
    a1 = Author(name="Alice Smith")
    a2 = Author(name="Bob Jones")
    db_session.add_all([a1, a2])
    paper = Paper(title="The Big Result", year=2024)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=paper.id, author_id=a1.id, position=0))
    db_session.add(PaperAuthor(paper_id=paper.id, author_id=a2.id, position=1))
    await db_session.flush()
    assert await ensure_citation_key(db_session, paper) == "smith2024big"
