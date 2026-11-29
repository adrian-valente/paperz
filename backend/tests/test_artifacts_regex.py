"""Tests for the regex artifact pass (``paperz.pipeline.artifacts_regex``; T20, design §6.4 5a).

True and false positives for every pattern family, URL normalization/dedup, the ``references``
label for hits in the reference list, and the ``db`` tests for ``store_regex_artifacts``
(idempotent replace, dedup by ``(paper_id, url)``, never touching human/LLM rows). No network.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, SectionKind, SourceName
from paperz.contracts.parsing import ParsedSection
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.artifacts_regex import (
    REFERENCES_LABEL,
    ArtifactHit,
    extract_artifact_hits,
    store_regex_artifacts,
)

pytestmark = pytest.mark.db


def section(text: str, kind: SectionKind = SectionKind.OTHER, ordinal: int = 0) -> ParsedSection:
    return ParsedSection(ordinal=ordinal, kind=kind, heading="H", text=text)


def hits_by_url(hits: list[ArtifactHit]) -> dict[str, ArtifactHit]:
    return {h.url: h for h in hits}


# --- dataset DOIs ---------------------------------------------------------------------------------


def test_dataset_dois_are_found_with_doi_org_urls() -> None:
    text = (
        "Data are in Zenodo (https://doi.org/10.5281/zenodo.7051234), figshare "
        "10.6084/m9.figshare.1234567, Dryad doi:10.5061/dryad.ab12cd34 "
        "and OSF 10.17605/OSF.IO/abc12."
    )
    hits = hits_by_url(extract_artifact_hits([section(text, SectionKind.DATA_AVAILABILITY)]))
    assert hits["https://doi.org/10.5281/zenodo.7051234"].kind is ArtifactKind.DATASET
    assert hits["https://doi.org/10.6084/m9.figshare.1234567"].kind is ArtifactKind.DATASET
    assert hits["https://doi.org/10.5061/dryad.ab12cd34"].kind is ArtifactKind.DATASET
    assert hits["https://doi.org/10.17605/osf.io/abc12"].kind is ArtifactKind.DATASET
    assert all("(data_availability)" in h.label for h in hits.values())


def test_dataset_doi_false_positives() -> None:
    # Other registrants, missing digits, bare mentions: no hits.
    text = (
        "See 10.1038/s41586-021-03819-2 and 10.1101/2020.05.01.123456. "
        "Zenodo without a DOI, 10.5281/zenodo.abc, 10.5061/dryad. and 10.17605/osf.io/"
    )
    assert extract_artifact_hits([section(text)]) == []


# --- accessions -----------------------------------------------------------------------------------


def test_accessions_are_found_with_repository_urls() -> None:
    text = (
        "GEO GSE147492 and GSM123456; SRA SRR123456, SRP123456 and PRJNA123456; "
        "ENA ERR123456 and ERP123456; ArrayExpress E-MTAB-1234; ProteomeXchange PXD012345."
    )
    hits = hits_by_url(extract_artifact_hits([section(text)]))
    assert set(hits) == {
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE147492",
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM123456",
        "https://www.ncbi.nlm.nih.gov/sra/SRR123456",
        "https://www.ncbi.nlm.nih.gov/sra/SRP123456",
        "https://www.ncbi.nlm.nih.gov/bioproject/PRJNA123456",
        "https://www.ebi.ac.uk/ena/browser/view/ERR123456",
        "https://www.ebi.ac.uk/ena/browser/view/ERP123456",
        "https://www.ebi.ac.uk/arrayexpress/experiments/E-MTAB-1234",
        "https://proteomecentral.proteomexchange.org/cgi-bin/dataset?ID=PXD012345",
    }
    assert all(h.kind is ArtifactKind.DATASET for h in hits.values())


def test_accession_false_positives() -> None:
    text = "GEO and SRA without ids, GSE12, GSM9, SRR1, plain ERR text, E-MTAB-, PXD1."
    assert extract_artifact_hits([section(text)]) == []


def test_pdb_id_only_matches_in_context() -> None:
    hits = hits_by_url(
        extract_artifact_hits(
            [
                section(
                    "Structures were deposited in the PDB under accession 7ABC and 6xyz. "
                    + "x" * 100
                    + " The value 7DEF was measured."
                )
            ]
        )
    )
    # 7ABC and 6XYZ are near "PDB"; 7DEF is more than 60 chars away from it.
    assert set(hits) == {
        "https://www.rcsb.org/structure/7ABC",
        "https://www.rcsb.org/structure/6XYZ",
    }
    assert all(h.kind is ArtifactKind.DATASET for h in hits.values())
    hits2 = hits_by_url(
        extract_artifact_hits([section("The Protein Data Bank entry 1ABC is cited.")])
    )
    assert set(hits2) == {"https://www.rcsb.org/structure/1ABC"}


# --- code repository URLs -------------------------------------------------------------------------


def test_repo_urls_are_normalized_to_the_repo_root() -> None:
    text = (
        "Code at https://github.com/owner/repo, https://github.com/other/repo.git/tree/main, "
        "www.gitlab.com/group/proj, https://bitbucket.org/team/code, "
        "https://huggingface.co/datasets/org/data and https://huggingface.co/org/model. "
        "Also bare github.com/someone/something in text."
    )
    hits = hits_by_url(extract_artifact_hits([section(text, SectionKind.CODE_AVAILABILITY)]))
    assert set(hits) == {
        "https://github.com/owner/repo",
        "https://github.com/other/repo",
        "https://gitlab.com/group/proj",
        "https://bitbucket.org/team/code",
        "https://huggingface.co/datasets/org/data",
        "https://huggingface.co/org/model",
        "https://github.com/someone/something",
    }
    assert hits["https://github.com/owner/repo"].kind is ArtifactKind.CODE
    assert hits["https://huggingface.co/datasets/org/data"].kind is ArtifactKind.DATASET
    assert hits["https://huggingface.co/org/model"].kind is ArtifactKind.CODE
    assert all("(code_availability)" in h.label for h in hits.values())


def test_repo_url_false_positives() -> None:
    text = "Available on github.com and https://github.com (no repo), see gitlab.org docs."
    assert extract_artifact_hits([section(text)]) == []


def test_hits_are_deduplicated_by_url_and_labeled_with_the_section() -> None:
    text = "Deposited at https://github.com/a/b in two places: https://github.com/a/b again."
    hits = extract_artifact_hits(
        [
            section(text, SectionKind.METHODS, ordinal=3),
            section("Nothing here.", SectionKind.RESULTS, ordinal=4),
        ]
    )
    assert len(hits) == 1
    assert hits[0].label == "https://github.com/a/b (methods)"


def test_reference_list_hits_are_labeled_references() -> None:
    # A cited tool's repository appears in the bibliography, not in a body section.
    hits = extract_artifact_hits(
        [section("We used their tool.")],
        reference_texts=["Doe J (2020). Tool. https://github.com/doe/tool. J Tools."],
    )
    assert len(hits) == 1
    assert hits[0].url == "https://github.com/doe/tool"
    assert hits[0].label == f"https://github.com/doe/tool ({REFERENCES_LABEL})"


# --- db: store_regex_artifacts -------------------------------------------------------------------


async def test_store_regex_artifacts_replaces_and_dedupes(db_session: AsyncSession) -> None:
    paper = Paper(doi="10.5555/t20-art", title="Artifacts test")
    db_session.add(paper)
    await db_session.flush()

    hits = [
        ArtifactHit(
            url="https://doi.org/10.5281/zenodo.1",
            kind=ArtifactKind.DATASET,
            label="10.5281/zenodo.1 (data_availability)",
            match="10.5281/zenodo.1",
        ),
        ArtifactHit(
            url="https://github.com/a/b",
            kind=ArtifactKind.CODE,
            label="https://github.com/a/b (methods)",
            match="https://github.com/a/b",
        ),
    ]
    assert await store_regex_artifacts(db_session, paper.id, hits) == 2

    # A human/LLM row for the same URL must not be deleted nor duplicated.
    llm_row = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.CODE,
        url="https://github.com/a/b",
        source=SourceName.LLM_EXTRACTED,
        label="code",
    )
    db_session.add(llm_row)
    await db_session.flush()

    hits2 = [
        *hits,
        ArtifactHit(
            url="https://doi.org/10.5061/dryad.xy1", kind=ArtifactKind.DATASET, label="l", match="m"
        ),
    ]
    # the regex rows are replaced: zenodo is re-inserted, dryad is new, github is skipped
    # because the llm row owns that url now.
    assert await store_regex_artifacts(db_session, paper.id, hits2) == 2

    rows = (
        (
            await db_session.execute(
                select(Artifact).where(Artifact.paper_id == paper.id).order_by(Artifact.url)
            )
        )
        .scalars()
        .all()
    )
    by_url = {r.url: r for r in rows}
    assert set(by_url) == {
        "https://doi.org/10.5281/zenodo.1",
        "https://github.com/a/b",
        "https://doi.org/10.5061/dryad.xy1",
    }
    assert by_url["https://github.com/a/b"].source == SourceName.LLM_EXTRACTED  # untouched
    assert by_url["https://doi.org/10.5281/zenodo.1"].source == SourceName.REGEX_EXTRACTED
    assert by_url["https://doi.org/10.5061/dryad.xy1"].source == SourceName.REGEX_EXTRACTED

    # Re-running with the original hits removes the dryad row again (regex rows are replaced).
    await store_regex_artifacts(db_session, paper.id, hits)
    rows = (
        (await db_session.execute(select(Artifact).where(Artifact.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert {r.url for r in rows} == {"https://doi.org/10.5281/zenodo.1", "https://github.com/a/b"}
    assert all(
        r.source != SourceName.REGEX_EXTRACTED or r.url != "https://doi.org/10.5061/dryad.xy1"
        for r in rows
    )
