"""Tests for an author list is never a reference title (follow-up).

The live-DB case: a reference whose stored title is "Bradley Efron, Robert J Tibshirani" (the
book *An Introduction to the Bootstrap*) — an author list where the title should be. The rules:

- :func:`paperz.pipeline.references.looks_like_author_list` recognizes person-name lists
 (capitalized given names/initials + family names, separated by commas / "and" / "&", no
 lowercase function words) and is conservative: real titles with commas ("Deep, Wide and
 Sparse: ...", "Mastering the game of Go ...") still pass;
- :func:`~paperz.pipeline.reference_resolution.parse_raw_reference` never returns an author list
 as the title — and keeps the names as authors (``first_author``) when there is no title;
- the title-search pass (:func:`_fields_for_edge`) never searches for an author list;
- GROBID references whose title field holds an author list are normalized to authors
 (:func:`~paperz.pipeline.references.normalize_parsed_reference`), so a raw citation never gets
 the author list as ``raw_title``;
- the ``TitleMatchSource`` contract check is an ``isinstance`` (not ``hasattr``), exercised with
 :class:`~paperz.contracts.fakes.FakeTitleMatchSourceClient`.

Pure unit tests plus db tests for the reference-matching and resolution passes. No network.
"""

import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import FakeSourceClient, FakeTitleMatchSourceClient, make_source_paper
from paperz.contracts.parsing import ParsedDocument, ParsedReference
from paperz.contracts.sources import SourceAuthor, SourcePaper
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.pipeline.reference_resolution import (
    _fields_for_edge,
    parse_raw_reference,
    stage_raw_references,
)
from paperz.pipeline.references import (
    apply_grobid_references,
    author_list_names,
    display_authors,
    fill_raw_reference_fields,
    looks_like_author_list,
    normalize_parsed_reference,
    synthesize_raw_reference,
)
from paperz.queue.reference_search import run_reference_search

pytestmark = pytest.mark.db

# --- the table of real cases: both directions -----------------------------------------------

AUTHOR_LISTS = [
    # the live-DB case (the book "An Introduction to the Bootstrap"):
    "Bradley Efron, Robert J Tibshirani",
    "Tomas Mikolov, Kai Chen, Greg Corrado, Jeffrey Dean",
    "Efron, B., Tibshirani, R.",  # "Family, Initials" form
    "Efron, B. and Tibshirani, R.",
    "Smith, J. A., Jones, B. C., et al.",
    "Ludwig van Beethoven, Richard Wagner",  # lowercase name particles are name tokens
    "V Quoc Le, Kyunghyun Cho",
    "Robert J Tibshirani, Bradley Efron",
    "Niket Tandon, and Bernt Schiele",
    "Bradley Efron and R. J. Tibshirani",  # "and" only, but with initials
]

REAL_TITLES = [
    "Deep, Wide and Sparse: A Unified Framework for Sparse Neural Networks",
    "Mastering the game of Go with deep neural networks and tree search",
    "Attention is all you need",
    "An Introduction to the Bootstrap",
    "War and Peace",  # "and" alone, single-word names: not a person list
    "Deep, Wide, Sparse",  # comma-separated single words: not a person list
    "NASA, ESA, JAXA",  # all-caps single words are not initials
    "Bread and Butter",
    "One, Two, Three: counting games",  # colon + lowercase: a title
    "Do we need hundreds of classifiers to solve real world problems",
    # Title Case titles joined by "and" (live-DB dry run of the re-derivation, sprint 4):
    "Prefix Sums and Their Applications",
    "Macrophage Phenotypes Regulate Scar Formation and Chronic Wound Healing",
    "Discrete Mathematics and Its Applications",
    "Information Science and Statistics",
    "Integral Equations and Operator Theory",
]


@pytest.mark.parametrize("text", AUTHOR_LISTS)
def test_author_lists_are_detected(text: str) -> None:
    assert looks_like_author_list(text), text
    assert author_list_names(text), text  # the names are recoverable


@pytest.mark.parametrize("text", REAL_TITLES)
def test_real_titles_with_commas_still_pass(text: str) -> None:
    assert not looks_like_author_list(text), text


def test_author_list_names_split_on_commas_and_and() -> None:
    assert author_list_names("Bradley Efron, Robert J Tibshirani") == [
        "Bradley Efron",
        "Robert J Tibshirani",
    ]
    assert author_list_names("Efron, B. and Tibshirani, R.") == [
        "Efron",
        "B.",
        "Tibshirani",
        "R.",
    ]
    assert author_list_names("Attention is all you need") == []


# --- parse_raw_reference: the author list is not the title, the names stay authors -----------


def test_parse_raw_reference_author_list_only_raw_string() -> None:
    # the live case: the whole raw reference is just the author list (+ year)
    fields = parse_raw_reference("Bradley Efron, Robert J Tibshirani (1993)")
    assert fields.title is None
    assert fields.year == 1993
    assert fields.first_author == "Bradley Efron"
    assert fields.surname == "efron"


def test_parse_raw_reference_author_list_plus_real_title() -> None:
    fields = parse_raw_reference(
        "Bradley Efron, Robert J Tibshirani. An Introduction to the Bootstrap. "
        "(1993). Chapman & Hall."
    )
    assert fields.title == "An Introduction to the Bootstrap"
    assert fields.year == 1993
    assert fields.first_author == "Bradley Efron"


def test_parse_raw_reference_initials_author_list_only() -> None:
    fields = parse_raw_reference("Efron, B., Tibshirani, R. 1993.")
    assert fields.title is None
    assert fields.year == 1993
    assert fields.first_author == "Efron"


def test_parse_raw_reference_real_title_with_comma_is_the_title() -> None:
    fields = parse_raw_reference(
        "Some authors. Deep, Wide and Sparse: A Unified Framework. (2019). Venue."
    )
    assert fields.title == "Deep, Wide and Sparse: A Unified Framework"
    assert fields.first_author == "Some authors"


# --- _fields_for_edge: the search query is never an author list -------------------------------


def _edge(raw: str) -> Citation:
    return Citation(
        citing_id=uuid.uuid4(), cited_id=None, raw_reference=raw, sources=["s2"], contexts=[]
    )


def test_fields_for_edge_never_searches_an_author_list() -> None:
    edge = _edge("Bradley Efron, Robert J Tibshirani (1993)")
    fields = _fields_for_edge(edge, None)
    assert fields.title is None
    assert fields.first_author == "Bradley Efron"


def test_fields_for_edge_skips_doc_reference_whose_title_is_an_author_list() -> None:
    # GROBID put the names in the title field; the raw string carries the real title
    doc = ParsedDocument(
        references=[
            ParsedReference(
                key="b0",
                title="Bradley Efron, Robert J Tibshirani",
                authors=["Bradley Efron", "Robert J Tibshirani"],
                year=1993,
            ),
            ParsedReference(key="b1", title="An Introduction to the Bootstrap", year=1993),
        ]
    )
    edge = _edge("Bradley Efron, Robert J Tibshirani. An Introduction to the Bootstrap. (1993)")
    fields = _fields_for_edge(edge, doc)
    assert fields.title == "An Introduction to the Bootstrap"
    assert fields.year == 1993


def test_fields_for_edge_uses_parsed_doc_title_when_present() -> None:
    doc = ParsedDocument(
        references=[
            ParsedReference(
                key="b0",
                title="Corpus of linguistic acceptability",
                authors=["Alex Warstadt"],
                year=2018,
            )
        ]
    )
    edge = _edge("Alex Warstadt. Corpus of linguistic acceptability. (2018). arXiv")
    fields = _fields_for_edge(edge, doc)
    assert fields.title == "Corpus of linguistic acceptability"
    assert fields.first_author == "Alex Warstadt"


# --- references.py: GROBID references whose title field is an author list ----------------------


def test_normalize_parsed_reference_moves_author_list_title_to_authors() -> None:
    ref = ParsedReference(key="b0", title="Bradley Efron, Robert J Tibshirani", year=1993)
    normalized = normalize_parsed_reference(ref)
    assert normalized.title is None
    assert normalized.authors == ["Bradley Efron", "Robert J Tibshirani"]
    assert normalized.year == 1993


def test_normalize_parsed_reference_keeps_real_titles_and_existing_authors() -> None:
    ref = ParsedReference(
        key="b0", title="An Introduction to the Bootstrap", authors=["Bradley Efron"], year=1993
    )
    assert normalize_parsed_reference(ref) is ref
    # an author-list title with authors already present: authors win, title cleared
    ref2 = ParsedReference(
        key="b1", title="Bradley Efron, Robert J Tibshirani", authors=["Bradley Efron"]
    )
    normalized2 = normalize_parsed_reference(ref2)
    assert normalized2.title is None
    assert normalized2.authors == ["Bradley Efron"]


def test_synthesize_raw_reference_keeps_author_list_in_authors_part() -> None:
    ref = ParsedReference(key="b0", title="Bradley Efron, Robert J Tibshirani", year=1993)
    raw = synthesize_raw_reference(ref)
    assert raw == "Bradley Efron, Robert J Tibshirani. (1993)"
    assert "An Introduction" not in raw


def test_fill_raw_reference_fields_never_stores_author_list_as_raw_title() -> None:
    edge = _edge("Bradley Efron, Robert J Tibshirani (1993)")
    ref = ParsedReference(key="b0", title="Bradley Efron, Robert J Tibshirani", year=1993)
    fill_raw_reference_fields(edge, ref)
    assert edge.raw_title is None
    assert edge.raw_authors == "B. Efron, R. J. Tibshirani"
    assert edge.raw_year == 1993


async def test_apply_grobid_references_stores_author_list_reference_as_authors(
    db_session: AsyncSession,
) -> None:
    citing = Paper(doi="10.5555/t42-citing", title="Citing", year=2024)
    db_session.add(citing)
    await db_session.flush()
    doc = ParsedDocument(
        references=[
            ParsedReference(key="b0", title="Bradley Efron, Robert J Tibshirani", year=1993),
            ParsedReference(
                key="b1",
                title="An Introduction to the Bootstrap",
                authors=["Bradley Efron", "Robert J Tibshirani"],
                year=1993,
                venue="Chapman & Hall",
            ),
        ]
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=doc)
    assert stats.raw_edges_created == 2
    rows = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    # the author-list-titled reference: no title, names as authors
    frag = next(r for r in rows if r.raw_title is None)
    assert frag.raw_authors == "B. Efron, R. J. Tibshirani"
    assert frag.raw_year == 1993
    assert frag.raw_reference == "Bradley Efron, Robert J Tibshirani. (1993)"
    # the real reference is untouched by the rule
    real = next(r for r in rows if r.raw_title is not None)
    assert real.raw_title == "An Introduction to the Bootstrap"
    assert real.raw_authors == display_authors(["Bradley Efron", "Robert J Tibshirani"])
    assert real.raw_venue == "Chapman & Hall"


# --- the title-search pass: author lists are not searched; TitleMatchSource isinstance ---------


async def make_citing(session: AsyncSession) -> Paper:
    paper = Paper(doi=f"10.5555/t42-{uuid.uuid4().hex[:8]}", title="Citing", year=2024)
    session.add(paper)
    await session.flush()
    return paper


async def add_raw_edge(session: AsyncSession, citing: Paper, raw: str) -> Citation:
    edge = Citation(
        citing_id=citing.id, cited_id=None, raw_reference=raw, sources=["s2"], contexts=[]
    )
    session.add(edge)
    await session.flush()
    return edge


async def test_staging_does_not_search_an_author_list(
    db_session: AsyncSession,
) -> None:
    """An author list is never a title: the parse staging classifies the edge not_searchable and
    never queries any source; the background job would not search it either."""
    citing = await make_citing(db_session)
    edge = await add_raw_edge(db_session, citing, "Bradley Efron, Robert J Tibshirani (1993)")
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    stats = await stage_raw_references(db_session, citing=citing, clients={SourceName.S2: s2})
    assert stats.not_searchable == 1
    assert s2.calls == [] and s2.queries == []  # no batch, no search: the list was never a query
    await db_session.refresh(edge)
    assert edge.cited_id is None
    assert edge.search_status == ReferenceSearchStatus.NOT_SEARCHABLE
    assert edge.raw_title is None  # never stored as the title
    assert edge.raw_authors == "B. Efron"  # the names are kept as authors
    assert edge.raw_year == 1993


async def test_job_searches_a_real_title_through_title_match_source(
    db_session: AsyncSession,
) -> None:
    """The background job (not the parse step) title-searches: a real title goes through
    ``search_match`` and links on a confident match."""
    from tests.test_reference_search_job import add_pending_edge

    citing = await make_citing(db_session)
    title = "Corpus of linguistic acceptability"
    await add_pending_edge(
        db_session, citing, f"Alex Warstadt. {title}. (2018).", raw_title=title, raw_year=2018
    )
    match = make_source_paper(
        SourceName.S2,
        s2_id="a" * 40,
        doi="10.48550/arxiv.1805.12471",
        title="Corpus of Linguistic Acceptability",
        year=2018,
    )
    match.authors = [SourceAuthor(name="Alex Warstadt")]
    s2 = FakeTitleMatchSourceClient(SourceName.S2, papers=[match])
    stats = await run_reference_search(
        db_session,
        clients={SourceName.S2: s2, SourceName.CROSSREF: FakeSourceClient(SourceName.CROSSREF)},
    )
    assert s2.queries == [title]  # the real title was searched via search_match
    assert stats.queries == 1
    assert stats.linked_s2 == 1
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert edges[0].cited_id is not None


async def test_job_ignores_a_client_without_title_match_support(
    db_session: AsyncSession,
) -> None:
    """The ``TitleMatchSource`` check is ``isinstance`` (method-only protocol): a plain
    ``FakeSourceClient`` has no ``search_match`` and must be skipped, not crash."""
    from tests.test_reference_search_job import add_pending_edge

    citing = await make_citing(db_session)
    edge = await add_pending_edge(
        db_session,
        citing,
        "Alex Warstadt. Corpus of linguistic acceptability. (2018).",
        raw_title="Corpus of linguistic acceptability",
        raw_year=2018,
    )
    plain = FakeSourceClient(SourceName.S2)  # no search_match
    stats = await run_reference_search(
        db_session,
        clients={SourceName.S2: plain, SourceName.CROSSREF: FakeSourceClient(SourceName.CROSSREF)},
    )
    assert stats.queries == 0
    assert stats.no_match == 1  # no source could search: no match, but decided
    await db_session.refresh(edge)
    assert edge.cited_id is None
    assert edge.search_status == ReferenceSearchStatus.NO_MATCH


async def test_job_uses_title_match_source_protocol_check(
    db_session: AsyncSession,
) -> None:
    """A client that implements ``search_match`` (isinstance of the runtime-checkable
    ``TitleMatchSource``) is used even though it is not a ``SourceClient`` subclass."""
    from paperz.contracts.sources import TitleMatchSource

    class OnlyMatch:
        name = SourceName.S2

        def __init__(self) -> None:
            self.queries: list[str] = []

        async def search_match(self, query: str) -> SourcePaper | None:
            self.queries.append(query)
            return None

    from tests.test_reference_search_job import add_pending_edge

    client = OnlyMatch()
    assert isinstance(client, TitleMatchSource)
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, "Some title here. (2020).", raw_title="Some title here", raw_year=2020
    )
    clients: Mapping[SourceName, Any] = {
        SourceName.S2: client,
        SourceName.CROSSREF: FakeSourceClient(SourceName.CROSSREF),
    }
    stats = await run_reference_search(db_session, clients=clients)
    assert client.queries == ["Some title here"]
    assert stats.queries == 1 and stats.no_match == 1
