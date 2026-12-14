"""The ``PaperDetail`` preview fields (``GET /papers/{id}``) —
``reference_counts``, ``cited_by_count`` and ``note_preview``
(:mod:`paperz.library.counts`, filled by :func:`paperz.api.papers._detail`).

Covers: the counts on a fixture with linked, in-library, out-of-library and unresolved
references and human/LLM citation types; consistency with what
``GET /papers/{id}/citations?direction=out|in`` returns (counted client-side in the test);
the effective-type rule (a human classification overrides the LLM ones for its edge) and
the active-types-only rule; the schema defaults (existing callers and fakes keep working);
the note preview (first non-empty line, plain text, ≤ 140 chars, private to the caller —
another user's note never appears); and a no-N+1 query-count check on the detail route.
"""

import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import ClassificationSource, PaperStatus, PdfStatus, UserRole
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import ExternalIds
from paperz.library.counts import NOTE_PREVIEW_MAX_CHARS, paper_reference_counts, preview_of_note
from paperz.models.papers import Paper
from paperz.models.queue import StepTiming
from paperz.models.users import User, UserPaperState
from paperz.schemas.papers import (
    CitationsResponse,
    CitationTargetKind,
    PaperDetail,
    ReferenceCounts,
)
from tests.test_api_analysis_support import (
    make_citation,
    make_citation_classification,
    make_citation_type,
    make_paper,
)
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_library_counts import select_counter as select_counter  # fixture re-export

pytestmark = pytest.mark.db

#: What the test uses to count "in library" client-side from a citations response.
_NOT_IN_LIBRARY = (False,)  # in_library is a bool now


async def _resolved(db: AsyncSession, paper: Paper) -> None:
    db.add(StepTiming(paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
    await db.flush()


async def _fixture(db: AsyncSession) -> Paper:
    """The seeded dataset.

    ``target``'s references (direction=out): a linked in-library reference (LLM
    ``benchmarks``), a linked out-of-library stub (LLM ``reimplements`` + ``benchmarks``), an
    unresolved reference (human ``criticizes`` overriding an LLM ``benchmarks`` row) and a
    second linked in-library reference with no classification. Two papers cite ``target``:
    one in the library, one out-of-library stub (not counted in ``cited_by_count``). Returns the
    target paper.
    """
    target = await make_paper(db, "target", in_library=True)
    cited_in_library = await make_paper(db, "cited in library", in_library=True)
    cited_in_library_2 = await make_paper(db, "cited in library 2", in_library=True)
    stub = await make_paper(db, "reference stub", status=PaperStatus.UNPROCESSED, in_library=False)
    citer_in_library = await make_paper(db, "citer in library", in_library=True)
    citer_stub = await make_paper(
        db, "citer reference", status=PaperStatus.UNPROCESSED, in_library=False
    )

    benchmarks = await make_citation_type(db, "benchmarks")
    reimplements = await make_citation_type(db, "reimplements")
    criticizes = await make_citation_type(db, "criticizes")

    edge_llm = await make_citation(db, target, cited_in_library)
    await make_citation_classification(db, edge_llm, benchmarks)
    edge_stub = await make_citation(db, target, stub)
    await make_citation_classification(db, edge_stub, reimplements)
    await make_citation_classification(db, edge_stub, benchmarks)
    edge_unresolved = await make_citation(
        db, target, None, raw_reference="Doe, J. et al. 2020, Some venue."
    )
    await make_citation_classification(
        db, edge_unresolved, criticizes, source=ClassificationSource.HUMAN
    )
    await make_citation_classification(
        db, edge_unresolved, benchmarks
    )  # overridden by the human row
    await make_citation(db, target, cited_in_library_2)  # no classification

    await make_citation(db, citer_in_library, target)
    await make_citation(db, citer_stub, target)

    return target


async def _detail(client: httpx.AsyncClient, paper_id: UUID) -> PaperDetail:
    response = await client.get(f"/api/v1/papers/{paper_id}")
    assert response.status_code == 200
    return PaperDetail.model_validate(response.json())


# ------------------------------------------- reference_counts + cited_by_count
# ---------------------------------------------------------------------------


async def test_detail_reference_counts_and_cited_by(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    target = await _fixture(db)
    detail = await _detail(client, target.id)

    assert detail.reference_counts == ReferenceCounts(
        total=4,
        linked=3,
        in_library=2,
        unresolved=1,
        unprocessed=1,  # the reference stub (the two in-library references are in the library)
        by_type={"benchmarks": 2, "reimplements": 1, "criticizes": 1},
    )
    assert detail.cited_by_count == 1
    assert detail.note_preview is None  # TEST_USER has no note on this paper


async def test_detail_counts_match_the_citations_endpoints(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The collapsed-row counts equal what ``GET /papers/{id}/citations?direction=out|in``
    returns, counted client-side in the test."""
    target = await _fixture(db)
    detail = await _detail(client, target.id)

    out = await client.get(f"/api/v1/papers/{target.id}/citations", params={"direction": "out"})
    assert out.status_code == 200
    out_items = CitationsResponse.model_validate(out.json()).items
    assert len(out_items) == 4
    reference_counts = detail.reference_counts
    assert reference_counts is not None  # a library paper always carries the counts
    assert reference_counts.total == len(out_items)
    assert reference_counts.linked == sum(
        1 for item in out_items if item.kind is not CitationTargetKind.UNRESOLVED
    )
    assert reference_counts.unresolved == sum(
        1 for item in out_items if item.kind is CitationTargetKind.UNRESOLVED
    )
    assert reference_counts.in_library == sum(
        1 for item in out_items if item.kind is CitationTargetKind.LIBRARY
    )
    by_type: Counter[str] = Counter()
    for item in out_items:
        for assignment in item.types:  # the edge's effective types (human wins)
            by_type[assignment.key] += 1
    assert reference_counts.by_type == dict(by_type)

    in_response = await client.get(
        f"/api/v1/papers/{target.id}/citations", params={"direction": "in"}
    )
    assert in_response.status_code == 200
    in_items = CitationsResponse.model_validate(in_response.json()).items
    # Cited by lists library citers only: the reference citer is not listed at all (L2).
    assert len(in_items) == 1
    assert in_items[0].citing.in_library is True
    assert detail.cited_by_count == len(in_items) == 1


async def test_by_type_counts_active_types_only(db: AsyncSession) -> None:
    paper = await make_paper(db, "paper")
    cited = await make_paper(db, "cited")
    edge = await make_citation(db, paper, cited)
    active_type = await make_citation_type(db, "active_type")
    inactive_type = await make_citation_type(db, "inactive_type", active=False)
    await make_citation_classification(db, edge, active_type)
    await make_citation_classification(db, edge, inactive_type)

    counts = await paper_reference_counts(db, paper.id)
    assert counts == ReferenceCounts(
        total=1, linked=1, in_library=1, unresolved=0, unprocessed=0, by_type={"active_type": 1}
    )


async def test_reference_counts_empty(
    db: AsyncSession, client: httpx.AsyncClient, authed: None
) -> None:
    paper = await make_paper(db, "no edges")
    counts = await paper_reference_counts(db, paper.id)
    assert counts == ReferenceCounts()
    detail = await _detail(client, paper.id)
    assert detail.reference_counts == ReferenceCounts()
    assert detail.cited_by_count == 0
    assert detail.note_preview is None


async def test_detail_query_count_does_not_grow_with_edges(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, select_counter: dict[str, int]
) -> None:
    """No N+1: two papers differing only in the number of citation edges/classifications cost
    the same number of SELECTs on the detail route."""
    plain = await make_paper(db, "one edge")
    await make_citation(db, plain, await make_paper(db, "cited plain"))
    busy = await make_paper(db, "many edges")
    for i in range(5):
        edge = await make_citation(db, busy, await make_paper(db, f"cited {i}"))
        await make_citation_classification(db, edge, await make_citation_type(db, f"type {i}"))

    select_counter["selects"] = 0
    first = await _detail(client, plain.id)
    selects_plain = select_counter["selects"]
    select_counter["selects"] = 0
    second = await _detail(client, busy.id)
    selects_busy = select_counter["selects"]

    assert first.reference_counts is not None and first.reference_counts.total == 1
    assert second.reference_counts is not None and second.reference_counts.total == 5
    assert selects_plain == selects_busy


# --------------------------------------------------------------------------- note_preview
# ---------------------------------------------------------------------------


async def test_note_preview_is_the_callers_first_line(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, api_app: FastAPI
) -> None:
    paper = await make_paper(db, "noted")
    db.add(
        UserPaperState(
            user_id=TEST_USER.id,
            paper_id=paper.id,
            note_md="# Reading notes\n\nFirst line with **bold**, *italic*, `code` and "
            "[a link](https://example.com)\nsecond line",
        )
    )
    other = User(
        id=uuid.uuid4(),
        email="other@example.com",
        password_hash="not-a-real-hash",
        name="Other",
        role=UserRole.MEMBER,
    )
    db.add(other)
    await db.flush()
    db.add(UserPaperState(user_id=other.id, paper_id=paper.id, note_md="SECRET other user's note"))
    await db.flush()

    detail = await _detail(client, paper.id)
    assert detail.note_preview == "Reading notes"

    # As the other user the preview is their own note — never TEST_USER's.
    api_app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
        id=other.id, email=other.email, name=other.name, role=other.role, via="token"
    )
    try:
        other_detail = await _detail(client, paper.id)
        assert other_detail.note_preview == "SECRET other user's note"
        assert "Reading notes" not in (other_detail.note_preview or "")
    finally:
        api_app.dependency_overrides[current_user] = lambda: TEST_USER


@pytest.mark.parametrize(
    ("note_md", "expected"),
    [
        (None, None),
        ("", None),
        ("   \n\n \t \n", None),
        ("first\n\nsecond", "first"),
        ("\n\n   \n# Heading\nrest", "Heading"),
        ("- list item", "list item"),
        ("> quoted", "quoted"),
        ("**bold** and *italic* and `code` and ~~strike~~", "bold and italic and code and strike"),
        ("see [the paper](https://example.com/x) now", "see the paper now"),
        ("snake_case stays", "snake_case stays"),
        ("x" * 200, "x" * NOTE_PREVIEW_MAX_CHARS),
    ],
)
def test_preview_of_note(note_md: str | None, expected: str | None) -> None:
    preview = preview_of_note(note_md)
    assert preview == expected
    if preview is not None:
        assert len(preview) <= NOTE_PREVIEW_MAX_CHARS


# --------------------------------- schema defaults (callers and fakes keep working)
# ---------------------------------------------------------------------------


def test_paper_detail_new_fields_default() -> None:
    now = datetime.now(UTC)
    # The schema defaults: reference_counts / analysis_status are nullable (None until the
    # API fills them — the API sends an empty ReferenceCounts for a library paper, None for a
    # reference; see test_reference_counts_empty and the L2 scoping tests).
    detail = PaperDetail(
        id=uuid.uuid4(),
        title=None,
        authors=[],
        year=None,
        ids=ExternalIds(),
        in_library=True,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.UNKNOWN,
        created_at=now,
        updated_at=now,
    )
    assert detail.reference_counts is None
    assert detail.analysis_status is None
    assert detail.cited_by_count == 0
    ref_detail = detail.model_copy(update={"in_library": False})
    assert ref_detail.reference_counts is None
    assert ref_detail.analysis_status is None
    assert detail.note_preview is None


# ------------------------------------------- web / searching counts (R1) --------------------


async def test_reference_counts_web_searching_and_the_total_invariant(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """``ReferenceCounts`` gains ``web`` and ``searching``; ``unresolved`` excludes web
    references, so ``total == linked + web + unresolved`` and ``searching <= unresolved``."""
    from paperz.models.enums import ReferenceSearchStatus

    target = await make_paper(db, "target", in_library=True)
    cited = await make_paper(db, "cited", in_library=True)
    await make_citation(db, target, cited)  # linked
    web = await make_citation(
        db,
        target,
        None,
        raw_reference="Mock Author. A blog post. (2025).",
        sources=["grobid"],
    )
    web.raw_url = "https://github.com/example-org/repo"
    web.search_status = ReferenceSearchStatus.WEB
    pending = await make_citation(db, target, None, raw_reference="Doe, J. Some title. (2020).")
    pending.search_status = ReferenceSearchStatus.PENDING
    no_match = await make_citation(db, target, None, raw_reference="Roe, K. Other. (2019).")
    no_match.search_status = ReferenceSearchStatus.NO_MATCH
    await db.flush()

    counts = await paper_reference_counts(db, target.id)
    assert counts.total == 4
    assert counts.linked == 1
    assert counts.web == 1
    assert counts.searching == 1
    assert counts.unresolved == 2  # pending + no_match: web is excluded
    assert counts.total == counts.linked + counts.web + counts.unresolved
    assert counts.searching <= counts.unresolved

    detail = await _detail(client, target.id)
    assert detail.reference_counts is not None
    assert detail.reference_counts.web == 1
    assert detail.reference_counts.searching == 1
    assert detail.reference_counts.unresolved == 2

    # the citations endpoint: kind=web for the web edge, search_pending on the pending one
    out = await client.get(f"/api/v1/papers/{target.id}/citations", params={"direction": "out"})
    assert out.status_code == 200
    items = CitationsResponse.model_validate(out.json()).items
    by_kind: dict[CitationTargetKind, list[Any]] = {}
    for item in items:
        by_kind.setdefault(item.kind, []).append(item)
    assert len(by_kind[CitationTargetKind.LIBRARY]) == 1
    (web_item,) = by_kind[CitationTargetKind.WEB]
    assert web_item.search_pending is False
    assert web_item.raw_url == "https://github.com/example-org/repo"
    unresolved = by_kind[CitationTargetKind.UNRESOLVED]
    assert len(unresolved) == 2
    pending_item = next(i for i in unresolved if i.search_pending)
    assert pending_item.raw_reference is not None and "Some title" in pending_item.raw_reference
    other = next(i for i in unresolved if not i.search_pending)
    assert "Other" in (other.raw_reference or "")
