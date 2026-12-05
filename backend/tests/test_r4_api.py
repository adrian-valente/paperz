"""R4 tests: ``GET /papers`` — the free-form ``q`` search (title, author, year, effective label
name/alias; every term must match one of them) and the resolved-only default scope
(:func:`paperz.search.scope.library_predicate`), including a paper being re-resolved.

Marked ``db``; fixtures come from ``test_api_support`` like the other API tests. Assertions are
on membership (not equality): other db tests may have committed rows.
"""

import uuid

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.pipeline import StepName
from paperz.models.labels import Label, LabelAlias, PaperLabel
from paperz.models.papers import Paper
from paperz.models.queue import StepTiming
from paperz.schemas.papers import PaperListResponse
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_t44_support import add_author, make_label, make_paper, make_pool

pytestmark = pytest.mark.db


async def _mark_resolved(db: AsyncSession, paper: Paper) -> None:
    """The resolve step completed once for this paper (the runner writes a ``step_timings``
    row on every step commit)."""
    db.add(StepTiming(id=uuid.uuid4(), paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
    await db.flush()


async def _seed(db: AsyncSession) -> dict[str, Paper]:
    """A small library: the Vaswani paper (2017, labelled), the Sutton essay (2019), a
    paywalled needs_pdf paper, a merged-label paper and an unresolved stub."""
    vaswani = await make_paper(
        db,
        title="Attention Is All You Need",
        abstract="We propose the Transformer.",
        year=2017,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
    )
    await add_author(db, vaswani, "Ashish Vaswani")
    sutton = await make_paper(
        db,
        title="The Bitter Lesson",
        abstract="A essay about scaling.",
        year=2019,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
    )
    await add_author(db, sutton, "Rich Sutton")
    paywalled = await make_paper(
        db,
        title="A Paywalled Survey of Zzqxy",
        abstract="No open PDF.",
        year=2001,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    merged = await make_paper(
        db,
        title="Graphs in Zzqxy Land",
        abstract="About graphs.",
        year=2020,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
    )
    stub = await make_paper(
        db,
        title="An unresolved Zzqxy stub reference",
        abstract="Never processed.",
        year=2015,
        status=PaperStatus.QUEUED,
        pdf_status=PdfStatus.UNKNOWN,
        min_depth=3,
        is_seed=False,
    )
    for paper in (vaswani, sutton, paywalled, merged):
        await _mark_resolved(db, paper)

    pool = await make_pool(db, "Topics")
    transformers = await make_label(db, pool, "Transformers")
    db.add(
        LabelAlias(
            id=uuid.uuid4(), label_id=transformers.id, pool_id=pool.id, alias="attention models"
        )
    )
    db.add(
        PaperLabel(
            id=uuid.uuid4(),
            paper_id=vaswani.id,
            label_id=transformers.id,
            source=PaperLabelSource.LLM,
            rejected=False,
        )
    )
    # A label merged into "Transformers": its rows count for the target, and its old name is
    # an alias of the target (design §9.5).
    old = Label(
        id=uuid.uuid4(),
        pool_id=pool.id,
        name="Self-attention",
        created_by=LabelCreatedBy.USER,
        merged_into=transformers.id,
    )
    db.add(old)
    await db.flush()
    db.add(
        LabelAlias(
            id=uuid.uuid4(), label_id=transformers.id, pool_id=pool.id, alias="Self-attention"
        )
    )
    db.add(
        PaperLabel(
            id=uuid.uuid4(),
            paper_id=merged.id,
            label_id=old.id,
            source=PaperLabelSource.LLM,
            rejected=False,
        )
    )
    # A label the user removed from the paywalled paper: not effective, never matched.
    removed = await make_label(db, pool, "Removed label")
    db.add(
        PaperLabel(
            id=uuid.uuid4(),
            paper_id=paywalled.id,
            label_id=removed.id,
            source=PaperLabelSource.LLM,
            rejected=False,
        )
    )
    db.add(
        PaperLabel(
            id=uuid.uuid4(),
            paper_id=paywalled.id,
            label_id=removed.id,
            source=PaperLabelSource.HUMAN,
            rejected=True,
        )
    )
    await db.flush()
    return {
        "vaswani": vaswani,
        "sutton": sutton,
        "paywalled": paywalled,
        "merged": merged,
        "stub": stub,
    }


def _ids(response: httpx.Response) -> set[str]:
    body = PaperListResponse.model_validate(response.json())
    return {str(item.id) for item in body.items}


async def _get(client: httpx.AsyncClient, **params: str | int | bool) -> set[str]:
    response = await client.get("/api/v1/papers", params=params)
    assert response.status_code == 200, response.text
    return _ids(response)


# --------------------------------------------------------------------------- free-form q
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("q", "expected_keys", "absent_keys"),
    [
        # author + year
        ("vaswani 2017", ["vaswani"], ["sutton"]),
        # title + author, order-free
        ("attention vaswani", ["vaswani"], ["sutton"]),
        # quoted phrase stays one term
        ('"bitter lesson"', ["sutton"], ["vaswani"]),
        ("sutton 2019", ["sutton"], ["vaswani"]),
        # the last term works as a prefix while typing
        ("vasw", ["vaswani"], []),
        ("bitt", ["sutton"], []),
        # a 4-digit term alone matches the year
        ("2017", ["vaswani"], ["sutton", "paywalled"]),
        # effective label name and alias (the merged-label paper carries the target too)
        ("transformers", ["vaswani", "merged"], ["sutton"]),
        ("attention models", ["vaswani", "merged"], []),
        # a merged label resolves to its target (row on the merged label, target's name)
        ("transformers graphs", ["merged"], ["vaswani"]),
        ('"self-attention"', ["vaswani", "merged"], ["sutton"]),
        # every term must match one of the fields: no paper is both Vaswani and 2019
        ("vaswani 2019", [], ["vaswani", "sutton"]),
        # nonsense matches nothing
        ("zzqxwvut", [], ["vaswani", "sutton"]),
    ],
)
async def test_q_free_form_examples(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    q: str,
    expected_keys: list[str],
    absent_keys: list[str],
) -> None:
    seeded = await _seed(db)
    ids = await _get(client, q=q, limit=200)
    for key in expected_keys:
        assert str(seeded[key].id) in ids, f"{q!r} should match {key}"
    for key in absent_keys:
        assert str(seeded[key].id) not in ids, f"{q!r} should not match {key}"


async def test_q_escapes_like_wildcards(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    special = await make_paper(
        db,
        title="100%_off\\special Zzqxy title",
        abstract="Wildcards.",
        year=2022,
        status=PaperStatus.READY,
    )
    await _mark_resolved(db, special)
    plain = await make_paper(
        db,
        title="A plain Zzqxy paper",
        abstract="Nothing special.",
        year=2022,
        status=PaperStatus.READY,
    )
    await _mark_resolved(db, plain)
    await db.flush()

    # A bare % / _ / \ must not act as a wildcard (it would match every paper): only the
    # paper whose title contains them literally matches.
    for q in ("%", "_", "\\"):
        ids = await _get(client, q=q)
        assert str(special.id) in ids, q
        assert str(plain.id) not in ids, q
    # …and the same terms as parts of a longer term.
    ids = await _get(client, q="100%_off")
    assert str(special.id) in ids
    assert str(plain.id) not in ids
    ids = await _get(client, q="off\\special")
    assert str(special.id) in ids
    assert str(plain.id) not in ids


async def test_q_rejected_label_is_not_effective(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seeded = await _seed(db)
    ids = await _get(client, q="removed label")
    assert str(seeded["paywalled"].id) not in ids
    # The label name alone does not match any paper.
    assert str(seeded["vaswani"].id) not in ids


async def test_q_unaccent_when_the_extension_is_installed(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """Without the ``unaccent`` extension accents must match exactly; installing it (a trusted
    extension since PG13) makes the comparison accent-insensitive with no code change."""
    cafe = await make_paper(
        db,
        title="Café Society Zzqxy",
        abstract="Accents.",
        year=2023,
        status=PaperStatus.READY,
    )
    await _mark_resolved(db, cafe)
    await db.flush()
    # The test database does not have the extension: "cafe" does not match "Café".
    assert str(cafe.id) not in await _get(client, q="cafe")
    await db.execute(text("CREATE EXTENSION IF NOT EXISTS unaccent"))
    assert str(cafe.id) in await _get(client, q="cafe")
    assert str(cafe.id) in await _get(client, q="CAFÉ")


# --------------------------------------------------------------------------- resolved-only scope
# ---------------------------------------------------------------------------


async def test_default_lists_resolved_papers_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seeded = await _seed(db)
    ids = await _get(client, limit=200)
    for key in ("vaswani", "sutton", "paywalled", "merged"):
        assert str(seeded[key].id) in ids, f"{key} is resolved and must be listed"
    # The never-processed stub is not listed by default …
    assert str(seeded["stub"].id) not in ids
    # … and show_unexplored=true lifts the restriction.
    ids_all = await _get(client, limit=200, show_unexplored="true")
    assert str(seeded["stub"].id) in ids_all


async def test_a_paper_being_re_resolved_stays_listed(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """A reprocess resets ``last_completed_step`` to NULL and the runner sets the status back
    to ``resolving`` — the paper already completed resolve once (a ``step_timings`` row), so
    it must not disappear from the Library."""
    paper = await make_paper(
        db,
        title="Re-resolved Zzqxy paper",
        abstract="Being reprocessed.",
        year=2018,
        status=PaperStatus.RESOLVING,
    )
    paper.last_completed_step = None  # the enqueuer's RESET_PROGRESS_SQL did this
    await _mark_resolved(db, paper)
    await db.flush()

    ids = await _get(client, limit=200)
    assert str(paper.id) in ids
    # A paper still waiting for its first resolve is hidden, though.
    waiting = await make_paper(
        db,
        title="Waiting Zzqxy paper",
        abstract="Queued for the first time.",
        year=2018,
        status=PaperStatus.QUEUED,
    )
    await db.flush()
    ids = await _get(client, limit=200)
    assert str(waiting.id) not in ids
    assert str(waiting.id) in await _get(client, limit=200, show_unexplored="true")


async def test_status_and_q_filters_compose_with_the_scope(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seeded = await _seed(db)
    # The Needs-PDF page's call keeps working.
    ids = await _get(client, status="needs_pdf", limit=200)
    assert str(seeded["paywalled"].id) in ids
    assert str(seeded["vaswani"].id) not in ids
    # q composes with the scope: the stub matches the query but is not resolved …
    assert str(seeded["stub"].id) not in await _get(client, q="zzqxy", limit=200)
    # … and with show_unexplored it comes back together with the search.
    ids = await _get(client, q="zzqxy", limit=200, show_unexplored="true")
    assert str(seeded["stub"].id) in ids
    assert str(seeded["paywalled"].id) in ids  # its title contains Zzqxy too
