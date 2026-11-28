"""Adversarial review of F1's Crossref title-match fallback (task F1 item 2).

Focus: can a WRONG DOI be attached to a URL-only paper by the confident-match rule
(``match_title_candidate``), and what happens to dedup/merges when it is?

``token_set_ratio`` is ``|A ∩ B| / min(|A|, |B|)``, so ANY candidate whose title tokens are a
subset of the slug's tokens scores a perfect 1.0 — including very short generic titles
("COVID-19 pneumonia", "Sputum") that share a couple of words with the real article's slug.
These tests pin down that behaviour (several fail against the current implementation) and show
the downstream consequence: the wrong DOI is claimed on the placeholder paper and an unrelated
paper that already owns that DOI is merged away.
"""

import uuid

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import (
    ExternalIds,
    SourceAuthor,
    SourcePaper,
)
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.resolve_url import (
    _title_tokens,
    match_title_candidate,
    slug_title_phrase,
    token_set_ratio,
)
from paperz.pipeline.steps.resolve import ResolveStep

CUREUS_URL = (
    "https://www.cureus.com/articles/32620-humidifier-use-and-prone-positioning-in-a-patient"
    "-with-severe-covid-19-pneumonia-and-endotracheal-tube-impaction-due-to-highly-viscous"
    "-sputum#!/"
)
CUREUS_URL_NO_FRAGMENT = CUREUS_URL.rsplit("#", 1)[0]
CUREUS_HOST = "www.cureus.com"
CUREUS_TITLE = (
    "Humidifier Use and Prone Positioning in a Patient with Severe COVID-19 Pneumonia and "
    "Endotracheal Tube Impaction Due to Highly Viscous Sputum"
)
CUREUS_DOI = "10.7759/cureus.32620"
_CUREUS_SLUG = slug_title_phrase(CUREUS_URL)
assert _CUREUS_SLUG is not None
CUREUS_SLUG: str = _CUREUS_SLUG


def hit(doi: str, title: str, landing_url: str | None = None) -> SourcePaper:
    return SourcePaper(
        source=SourceName.CROSSREF,
        ids=ExternalIds(doi=doi),
        title=title,
        authors=[SourceAuthor(name="Someone")],
        year=2020,
        landing_url=landing_url or f"https://www.cureus.com/articles/1-{doi.replace('/', '-')}",
    )


def real_hit() -> SourcePaper:
    return hit(CUREUS_DOI, CUREUS_TITLE)


# --- pure matcher: subset titles score a perfect 1.0 --------------------------------


def test_single_word_title_subset_scores_perfect() -> None:
    """A candidate titled just "Sputum" has its only token inside the slug -> ratio 1.0."""
    slug_tokens = _title_tokens(CUREUS_SLUG)
    candidate_tokens = _title_tokens("Sputum")
    assert candidate_tokens <= slug_tokens
    assert token_set_ratio(slug_tokens, candidate_tokens) == 1.0


def test_short_generic_title_is_a_confident_match() -> None:
    """REVIEW EXPECTATION: a generic 3-word title sharing words with the slug ("COVID-19
    pneumonia") must NOT be a confident match. Current rule: ratio = 3/3 = 1.0 -> matched."""
    generic = hit("10.9999/generic-review", "COVID-19 Pneumonia")
    match = match_title_candidate(CUREUS_SLUG, [generic, real_hit()], CUREUS_HOST)
    assert match is None or match.ids.doi == CUREUS_DOI, (
        f"generic subset title 'COVID-19 Pneumonia' (doi {generic.ids.doi}) was accepted: {match}"
    )


def test_same_host_generic_hit_listed_first_wins() -> None:
    """REVIEW EXPECTATION: among candidates, the real article (full-title match) must win over a
    host-consistent generic subset title. Current sort is (host, -ratio, position): both score
    ratio 1.0 and both are host-consistent, so the *position* (Crossref relevance) decides and a
    generic paper listed first is returned."""
    generic = hit("10.9999/generic-review", "COVID-19 Pneumonia")
    match = match_title_candidate(CUREUS_SLUG, [generic, real_hit()], CUREUS_HOST)
    assert match is not None and match.ids.doi == CUREUS_DOI, (
        f"wrong candidate chosen: {match and match.ids.doi} (title {match and match.title!r})"
    )


def test_real_match_still_wins_when_alone() -> None:
    """Sanity (should pass): the real full-title hit is matched."""
    match = match_title_candidate(CUREUS_SLUG, [real_hit()], CUREUS_HOST)
    assert match is not None and match.ids.doi == CUREUS_DOI


def test_truncated_slug_still_matches_full_title() -> None:
    """Sanity (should pass): publishers truncate long URLs; a slug covering only the first
    words of the title must still match the full title."""
    short_slug = "humidifier use and prone positioning in a patient with severe covid"
    match = match_title_candidate(short_slug, [real_hit()], CUREUS_HOST)
    assert match is not None and match.ids.doi == CUREUS_DOI


# --- downstream consequence: wrong DOI claimed + merge ---------------------------------


class FakeSearcher(FakeSourceClient):
    def __init__(self, hits: list[SourcePaper]) -> None:
        super().__init__(SourceName.CROSSREF)
        self._hits = hits
        self.search_queries: list[str] = []

    async def search_bibliographic(self, query: str, *, rows: int = 5) -> list[SourcePaper]:
        self.search_queries.append(query)
        return list(self._hits)


def make_ctx(session: AsyncSession, paper_id: uuid.UUID) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=None,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


@pytest.mark.db
async def test_wrong_doi_from_generic_match_is_claimed_and_merges_unrelated_paper(
    db_session: AsyncSession, settings: Settings
) -> None:
    """REVIEW EXPECTATION: when the title fallback can only find a generic subset match (a
    different paper's DOI), the resolve step must NOT claim that DOI on the placeholder paper —
    claiming it merges away the unrelated paper that already owns the DOI.

    Setup: an existing paper already has doi=10.9999/generic-review (the wrong candidate's
    DOI). The URL-only placeholder's landing page 403s and the Crossref search returns the
    generic hit first plus the real cureus hit. Current behaviour: the placeholder claims
    10.9999/generic-review and ``_claim_identifier`` merges the existing paper INTO the
    placeholder (keep=placeholder, drop=owner) — two unrelated papers become one row.
    """
    existing = Paper(
        status=PaperStatus.READY, title="Unrelated generic review", doi="10.9999/generic-review"
    )
    db_session.add(existing)
    await db_session.flush()
    existing_id = existing.id

    placeholder = Paper(status=PaperStatus.QUEUED)
    db_session.add(placeholder)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=placeholder.id,
            kind=ArtifactKind.LANDING_URL,
            url=CUREUS_URL,
            source=SourceName.HUMAN,
        )
    )
    await db_session.flush()

    generic = hit("10.9999/generic-review", "COVID-19 Pneumonia")
    searcher = FakeSearcher([generic, real_hit()])
    step = ResolveStep(clients={SourceName.CROSSREF: searcher}, settings=settings)
    with respx.mock(assert_all_called=False) as router:
        router.get(CUREUS_URL_NO_FRAGMENT).mock(
            return_value=httpx.Response(403, content=b"Forbidden")
        )
        result = await step.run(make_ctx(db_session, placeholder.id))
    assert result.outcome == "continue"

    row = (
        await db_session.execute(select(Paper).where(Paper.id == placeholder.id))
    ).scalar_one_or_none()
    still_there = (
        await db_session.execute(select(Paper).where(Paper.id == existing_id))
    ).scalar_one_or_none()
    assert row is not None and row.doi != "10.9999/generic-review", (
        f"wrong DOI claimed on the placeholder: doi={row and row.doi}"
    )
    assert still_there is not None, "the unrelated existing paper was merged away by the wrong DOI"
