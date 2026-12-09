"""Follow-up S1: the library list's sort orders (``GET /papers?sort=``) and their keyset cursor
(:mod:`paperz.library.sort`).

Each order is checked on a small library built for it (accents, case, punctuation, other
scripts, missing years / titles / authors, comma-form and initials-only author names), then
paged with a page size that puts a page boundary inside a run of equal keys, composed with the
filters, and across an arrival between two page requests. Invalid sorts and cursors are 422s.
"""

import base64
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.contracts.pipeline import StepName
from paperz.library.sort import (
    InvalidCursor,
    KeyValue,
    decode_cursor,
    encode_cursor,
    library_order,
)
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.models.queue import StepTiming
from paperz.schemas.papers import PaperListResponse, PaperListSort
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


async def _add(
    db: AsyncSession,
    title: str | None,
    *,
    year: int | None = None,
    authors: tuple[str, ...] = (),
    is_seed: bool = True,
    minutes: int = 0,
    resolved: bool = True,
) -> Paper:
    """A library paper (resolved once, so the default scope lists it; else a queued stub) with
    its authors in order; ``minutes`` after :data:`T0` is its ``created_at``."""
    paper = Paper(
        title=title,
        year=year,
        status=PaperStatus.READY if resolved else PaperStatus.QUEUED,
        pdf_status=PdfStatus.FOUND,
        is_seed=is_seed,
        min_depth=0 if is_seed else 1,
        created_at=T0 + timedelta(minutes=minutes),
    )
    db.add(paper)
    await db.flush()
    for position, name in enumerate(authors):
        author = Author(name=name)
        db.add(author)
        await db.flush()
        db.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=position))
    if resolved:
        db.add(StepTiming(paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
    await db.flush()
    return paper


async def _page(client: httpx.AsyncClient, **params: str | int | bool) -> PaperListResponse:
    response = await client.get("/api/v1/papers", params=params)
    assert response.status_code == 200, response.text
    return PaperListResponse.model_validate(response.json())


async def _titles(client: httpx.AsyncClient, **params: str | int | bool) -> list[str | None]:
    page = await _page(client, limit=200, **params)
    assert page.next_cursor is None
    return [item.title for item in page.items]


async def _all_pages(
    client: httpx.AsyncClient, limit: int, **params: str | int | bool
) -> list[UUID]:
    """Every id, page by page (``limit`` rows per page)."""
    ids: list[UUID] = []
    cursor: str | None = None
    for _ in range(100):
        query: dict[str, str | int | bool] = {**params, "limit": limit}
        if cursor is not None:
            query["cursor"] = cursor
        page = await _page(client, **query)
        assert len(page.items) <= limit
        ids.extend(item.id for item in page.items)
        cursor = page.next_cursor
        if cursor is None:
            return ids
        assert len(page.items) == limit
    raise AssertionError("pagination did not end")


# --------------------------------------------------------------------------- orders
# ---------------------------------------------------------------------------


async def test_default_sort_is_recent_newest_first(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _add(db, "Old", minutes=0)
    await _add(db, "Newest", minutes=20)
    await _add(db, "Middle", minutes=10)
    assert await _titles(client) == ["Newest", "Middle", "Old"]
    assert await _titles(client, sort="recent") == ["Newest", "Middle", "Old"]


async def test_title_sort_ignores_case_and_accents_and_puts_others_and_untitled_last(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    for title in (
        "zebra finches sing",
        "Émile and the Machines",
        "3D Gaussian Splatting",
        "Ζήτα: a Greek title",
        "attention is all you need",
        "Emile Zola Revisited",
        '"Why Should I Trust You?"',
        "BERT",
        "Ørsted Effects",
    ):
        await _add(db, title)
    await _add(db, None)
    await _add(db, "   ")
    titles = await _titles(client, sort="title")
    assert titles[:6] == [
        "attention is all you need",
        "BERT",
        "Émile and the Machines",  # the accent only breaks ties: "emile a…" < "emile z…"
        "Emile Zola Revisited",
        "Ørsted Effects",
        "zebra finches sing",
    ]
    # Not a Latin letter: punctuation and digits, then other scripts, after Z.
    assert titles[6:9] == [
        '"Why Should I Trust You?"',
        "3D Gaussian Splatting",
        "Ζήτα: a Greek title",
    ]
    # Untitled (NULL or blank: the same key, so in id order) last.
    assert len(titles) == 11
    assert set(titles[9:]) == {None, "   "}


async def test_year_sorts_put_papers_without_a_year_last_and_break_ties_by_title(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _add(db, "b 2019", year=2019)
    await _add(db, "No year", year=None)
    await _add(db, "A 2019", year=2019)
    await _add(db, "c 2021", year=2021)
    await _add(db, "Also no year", year=None)
    await _add(db, "d 2003", year=2003)
    assert await _titles(client, sort="year_desc") == [
        "c 2021",
        "A 2019",
        "b 2019",
        "d 2003",
        "Also no year",
        "No year",
    ]
    assert await _titles(client, sort="year_asc") == [
        "d 2003",
        "A 2019",
        "b 2019",
        "c 2021",
        "Also no year",
        "No year",
    ]


async def test_author_sort_by_first_author_family_name_then_title(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _add(db, "Attention", authors=("Ashish Vaswani", "Noam Shazeer"))
    await _add(db, "BERT", authors=("Devlin, Jacob", "Ming-Wei Chang"))  # comma form
    await _add(db, "Whisper", authors=("A. Radford", "J. W. Kim"))
    await _add(db, "CLIP", authors=("Alec Radford",))  # same family: then by title
    await _add(db, "Initials only", authors=("J. W.",))  # sorts by its last token: W
    await _add(db, "Châtelet", authors=("Émilie du Châtelet",))
    await _add(db, "ResNet", authors=("kaiming he",))  # case does not matter
    await _add(db, "Greek", authors=("Γιάννης Παπαδόπουλος",))
    await _add(db, "Anonymous", authors=())
    await _add(db, "Second author first?", authors=("Zed Zulu", "Aaron Aardvark"))
    assert await _titles(client, sort="author") == [
        "Châtelet",  # châtelet
        "BERT",  # devlin
        "ResNet",  # he
        "CLIP",  # radford, then title: CLIP < Whisper
        "Whisper",  # radford
        "Attention",  # vaswani
        "Initials only",  # w
        "Second author first?",  # zulu (the first author, not the alphabetically first)
        "Greek",  # not a Latin initial: after Z
        "Anonymous",  # no authors: last
    ]


# --------------------------------------------------------------------------- pagination
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sort", list(PaperListSort))
async def test_pages_never_repeat_or_skip_rows_across_equal_keys(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, sort: PaperListSort
) -> None:
    # Runs of equal keys longer than a page: same created_at, year, title and first author.
    for _ in range(7):
        await _add(db, "Same title", year=2020, authors=("Ada Lovelace",), minutes=5)
    for _ in range(3):
        await _add(db, None, year=None, authors=(), minutes=1)
    for n in range(4):
        await _add(db, f"Paper {n}", year=2018 + n, authors=(f"Author {n}",), minutes=n)
    everything = [item.id for item in (await _page(client, sort=sort.value, limit=200)).items]
    assert len(everything) == 14
    for limit in (1, 2, 3, 5):
        assert await _all_pages(client, limit, sort=sort.value) == everything


async def test_sort_composes_with_filters_and_pagination(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _add(db, "Graph attention", year=2018, authors=("Petar Velickovic",))
    await _add(db, "Graph convolution", year=2017, authors=("Thomas Kipf",))
    await _add(db, "Graph sampling", year=2017, authors=("Will Hamilton",))
    await _add(db, "Graph explored", year=2017, authors=("Aaron Explorer",), is_seed=False)
    await _add(db, "Graph too old", year=2010, authors=("Bob Old",))
    await _add(db, "Not about it", year=2017, authors=("Ann Other",))
    await _add(db, "Graph unresolved", year=2017, authors=("Una Resolved",), resolved=False)
    params: dict[str, str | int | bool] = {
        "sort": "author",
        "q": "graph",
        "is_seed": True,
        "year_from": 2015,
    }
    ids = await _all_pages(client, 1, **params)
    page = await _page(client, limit=200, **params)
    assert [item.title for item in page.items] == [
        "Graph sampling",  # hamilton
        "Graph convolution",  # kipf
        "Graph attention",  # velickovic
    ]
    assert ids == [item.id for item in page.items]
    assert await _titles(client, sort="year_asc", q="graph", is_seed=True, year_to=2017) == [
        "Graph too old",
        "Graph convolution",
        "Graph sampling",
    ]
    # show_unexplored lifts the library restriction under any sort.
    assert "Graph unresolved" in await _titles(client, sort="title", show_unexplored=True)


async def test_a_paper_arriving_between_pages_shifts_nothing(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    for n, title in enumerate(("Beta", "Delta", "Gamma", "Kappa")):
        await _add(db, title, minutes=n)
    for sort, early, minutes in (("title", "Alpha", 100), ("recent", "Newest", 200)):
        first = await _page(client, sort=sort, limit=2)
        assert first.next_cursor is not None
        # Sorts before the first page (an offset cursor would repeat the first page's last row).
        await _add(db, early, minutes=minutes)
        second = await _page(client, sort=sort, limit=10, cursor=first.next_cursor)
        seen = [item.title for item in first.items + second.items]
        assert early not in seen
        assert len(seen) == len(set(seen)) == 4 + (1 if sort == "recent" else 0)


# --------------------------------------------------------------------------- invalid input
# ---------------------------------------------------------------------------


async def test_invalid_sort_and_cursors_are_422(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    for n in range(3):
        await _add(db, f"Paper {n}", year=2000 + n, minutes=n)
    assert (await client.get("/api/v1/papers", params={"sort": "citations"})).status_code == 422
    assert (await client.get("/api/v1/papers", params={"sort": ""})).status_code == 422
    title_cursor = (await _page(client, sort="title", limit=1)).next_cursor
    assert title_cursor is not None
    # Another sort's cursor, a pre-S1 offset cursor, garbage.
    for sort, cursor in (("author", title_cursor), ("recent", "50"), ("title", "nope")):
        response = await client.get("/api/v1/papers", params={"sort": sort, "cursor": cursor})
        assert response.status_code == 422, (sort, cursor)
        assert response.json()["detail"] == "invalid cursor"


def test_cursor_round_trip_and_validation() -> None:
    order = library_order(PaperListSort.YEAR_DESC)
    values: list[KeyValue] = [2019, "attention", UUID(int=7)]
    assert decode_cursor(encode_cursor(order, values), order) == values
    assert decode_cursor(encode_cursor(order, [None, None, UUID(int=1)]), order) == [
        None,
        None,
        UUID(int=1),
    ]
    recent = library_order(PaperListSort.RECENT)
    when = datetime(2026, 12, 7, 10, 30, 0, 123456, tzinfo=UTC)
    assert decode_cursor(encode_cursor(recent, [when, UUID(int=2)]), recent) == [when, UUID(int=2)]
    wrong_type: list[KeyValue] = ["2019", "attention", UUID(int=7)]
    for bad in (
        encode_cursor(order, wrong_type),
        encode_cursor(order, [2**40, "attention", UUID(int=7)]),  # out of int4
        encode_cursor(recent, [when, UUID(int=2)]),  # another sort
        base64.urlsafe_b64encode(b'{"s":"year_desc","k":[2019]}').decode(),  # too few keys
        base64.urlsafe_b64encode(b'["year_desc"]').decode(),  # not an object
        "",
    ):
        with pytest.raises(InvalidCursor):
            decode_cursor(bad, order)
    with pytest.raises(InvalidCursor):  # the id is never NULL
        decode_cursor(encode_cursor(recent, [when, None]), recent)
