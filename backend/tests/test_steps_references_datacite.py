"""Tests for the ``references`` step's DataCite fallback: references whose DOI Crossref does
not know are looked up on DataCite, within the same per-citing-paper cap as the Crossref
lookups. Synthetic respx responses only; no live network."""

import re
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
import respx
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, SourceName
from paperz.contracts.sources import SourceClient
from paperz.pipeline.steps.reference_metadata import fetch_reference_metadata
from paperz.sources.datacite import DataCiteClient
from tests.fixture_support import Harness
from tests.test_steps_references import (
    S2_BATCH_URL,
    _citing_with_refs,
    _clients,
    _ref_paper,
)

pytestmark = pytest.mark.db

CROSSREF_WORKS = re.compile(r"https://api\.crossref\.org/works/.*")
DATACITE_DOIS = re.compile(r"https://api\.datacite\.org/dois/.*")

DATACITE_DOI = "10.9999/pz-dc-ref1"
CROSSREF_DOI = "10.5555/known-by-crossref"


def _datacite_envelope(doi: str) -> dict[str, Any]:
    return {
        "data": {
            "id": doi,
            "type": "dois",
            "attributes": {
                "doi": doi,
                "titles": [{"title": f"DataCite title {doi}"}],
                "creators": [{"name": "Ada Venn", "givenName": "Ada", "familyName": "Venn"}],
                "publisher": "Mock Synthetic Publisher",
                "publicationYear": 2026,
                "dates": [{"date": "2026-02-03", "dateType": "Issued"}],
                "descriptions": [
                    {
                        "description": (
                            f"DataCite abstract for {doi}, long enough to be an abstract."
                        ),
                        "descriptionType": "Abstract",
                    }
                ],
                "url": f"https://repo.example.org/abs/{doi}",
                "relatedIdentifiers": [],
            },
        }
    }


async def test_datacite_fills_references_crossref_does_not_know(
    db_session: AsyncSession,
) -> None:
    h = Harness()
    clients: dict[SourceName, SourceClient] = {
        **_clients(h),
        SourceName.DATACITE: DataCiteClient(h.source_http(SourceName.DATACITE)),
    }
    async with db_session as session:
        ref_dc = await _ref_paper(session, doi=DATACITE_DOI, status=PaperStatus.UNPROCESSED)
        ref_cr = await _ref_paper(session, doi=CROSSREF_DOI, status=PaperStatus.UNPROCESSED)
        citing = await _citing_with_refs(session, [ref_dc, ref_cr])
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(return_value=httpx.Response(200, json=[None, None]))
            crossref_calls: list[str] = []

            def crossref_work(request: httpx.Request) -> httpx.Response:
                crossref_calls.append(str(request.url))
                doi = unquote(str(request.url).rsplit("/", 1)[-1])
                if doi == CROSSREF_DOI:
                    return httpx.Response(
                        200,
                        json={
                            "message": {
                                "DOI": doi,
                                "title": [f"Crossref title {doi}"],
                                "abstract": f"Crossref abstract {doi}.",
                                "container-title": ["Journal of Crossref"],
                            }
                        },
                    )
                return httpx.Response(404, json={})

            router.get(CROSSREF_WORKS).mock(side_effect=crossref_work)

            def datacite_work(request: httpx.Request) -> httpx.Response:
                doi = unquote(str(request.url).rsplit("/", 1)[-1])
                if doi == DATACITE_DOI:
                    return httpx.Response(200, json=_datacite_envelope(doi))
                return httpx.Response(404, json={"errors": [{"status": "404"}]})

            router.get(DATACITE_DOIS).mock(side_effect=datacite_work)
            stats = await fetch_reference_metadata(session, citing.id, clients=clients)

        await session.flush()
        await session.refresh(ref_dc)
        await session.refresh(ref_cr)
        # Crossref knew one DOI; DataCite filled the other one's abstract.
        assert ref_cr.abstract == f"Crossref abstract {CROSSREF_DOI}."
        assert (ref_cr.field_sources or {}).get("abstract") == SourceName.CROSSREF
        assert ref_dc.abstract is not None and ref_dc.abstract.startswith("DataCite abstract")
        assert (ref_dc.field_sources or {}).get("abstract") == SourceName.DATACITE
        assert ref_dc.title == f"DataCite title {DATACITE_DOI}"
        assert stats.fetched == 2
        assert stats.abstracts_filled == 2
        # Both DOI lookups happened, Crossref first (2 calls), within the shared cap.
        assert len(crossref_calls) == 2
    await h.aclose()


async def test_datacite_fallback_shares_the_per_paper_cap(
    db_session: AsyncSession,
) -> None:
    from paperz.pipeline.steps.reference_metadata import CROSSREF_MAX_PER_PAPER

    h = Harness()
    clients: dict[SourceName, SourceClient] = {
        **_clients(h),
        SourceName.DATACITE: DataCiteClient(h.source_http(SourceName.DATACITE)),
    }
    async with db_session as session:
        refs = [
            await _ref_paper(session, doi=f"10.9999/pz-dc-cap{i}", status=PaperStatus.UNPROCESSED)
            for i in range(CROSSREF_MAX_PER_PAPER + 5)
        ]
        citing = await _citing_with_refs(session, refs)
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(
                return_value=httpx.Response(200, json=[None] * len(refs))
            )
            # Crossref knows none of them; DataCite knows all of them.
            router.get(CROSSREF_WORKS).mock(return_value=httpx.Response(404, json={}))
            datacite_calls: list[str] = []

            def datacite_work(request: httpx.Request) -> httpx.Response:
                doi = unquote(str(request.url).rsplit("/", 1)[-1])
                datacite_calls.append(doi)
                return httpx.Response(200, json=_datacite_envelope(doi))

            router.get(DATACITE_DOIS).mock(side_effect=datacite_work)
            stats = await fetch_reference_metadata(session, citing.id, clients=clients)
        # The cap bounds the DOI lookups of the whole call (Crossref + DataCite together):
        # 20 papers attempted, each got a Crossref 404 then a DataCite record.
        assert len(datacite_calls) == CROSSREF_MAX_PER_PAPER
        assert stats.abstracts_filled == CROSSREF_MAX_PER_PAPER
    await h.aclose()
