"""Review tests (T20): regex artifact precision.

Three precision defects in ``paperz.pipeline.artifacts_regex``, all demonstrable on plain text:

1. **Look-alike hosts.** The repo-URL regexes are not anchored on the left, so
   ``https://evilgithub.com/a/b`` or ``https://my-gitlab.com/x/y`` match the ``github.com`` /
   ``gitlab.com`` pattern inside the host and store a *wrong* URL (``https://github.com/a/b``)
   that points at a different repository than the text names.
2. **PDB "ids" that are years.** ``\b([1-9][A-Za-z0-9]{3})\b`` matches any 4-char digit-led token
   within 60 chars of "pdb"/"protein data bank" — including a publication year: "deposited in the
   Protein Data Bank (2019)" yields a bogus ``rcsb.org/structure/2019`` artifact.
3. **Case-sensitive dedup of accessions.** GEO/SRA/ENA accessions are case-insensitive, but the hit
   URL keeps the matched case, so ``GSE147492`` and ``gse147492`` in one paper produce two
   artifact rows for the same dataset instead of deduping by ``(paper_id, url)``.

Expected to FAIL against the current implementation (1-3); the true-positive tests PASS
(regression coverage). The 7 recorded GROBID fixtures produce no false positives with the current
regexes (verified by scanning them), so these are synthetic-but-realistic texts.
"""

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import ParsedSection
from paperz.pipeline.artifacts_regex import extract_artifact_hits


def section(text: str) -> ParsedSection:
    return ParsedSection(ordinal=0, kind=SectionKind.METHODS, heading="Methods", text=text)


def urls(text: str, reference_texts: list[str] | None = None) -> set[str]:
    return {
        h.url for h in extract_artifact_hits([section(text)], reference_texts=reference_texts or [])
    }


# --- expected to FAIL (defects) -----------------------------------------------------------------


def test_lookalike_hosts_are_not_matched() -> None:
    text = (
        "Code is at https://evilgithub.com/a/b and https://my-gitlab.com/x/y, "
        "mirrored on https://bitbucket.example.org/team/code."
    )
    assert urls(text) == set()


def test_pdb_year_is_not_an_accession() -> None:
    text = "Structures were deposited in the Protein Data Bank (2019) under accession 4HHB."
    assert urls(text) == {"https://www.rcsb.org/structure/4HHB"}


def test_lowercase_accession_is_found_and_normalized() -> None:
    # GEO/SRA accessions are case-insensitive; the current patterns are case-sensitive, so a
    # lowercase "gse147492" (as it appears in URLs/copy-paste) is missed entirely, and if both
    # cases occur the two hits would not dedup by (paper_id, url) either.
    assert urls("Data in GEO under gse147492.") == {
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE147492"
    }


# --- expected to PASS (true positives / regression) ----------------------------------------------


def test_true_positives_still_found() -> None:
    text = (
        "Data: Zenodo 10.5281/zenodo.7051234, GEO GSE147492, SRA SRR123456; "
        "code: https://github.com/owner/repo and https://huggingface.co/org/model."
    )
    assert urls(text) == {
        "https://doi.org/10.5281/zenodo.7051234",
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE147492",
        "https://www.ncbi.nlm.nih.gov/sra/SRR123456",
        "https://github.com/owner/repo",
        "https://huggingface.co/org/model",
    }


def test_real_hosts_with_subpaths_normalize_to_repo_root() -> None:
    text = "See https://github.com/owner/repo/tree/main/src and www.gitlab.com/g/p.git."
    assert urls(text) == {"https://github.com/owner/repo", "https://gitlab.com/g/p"}


def test_reference_list_hits_keep_the_references_label() -> None:
    hits = extract_artifact_hits(
        [section("We used their tool.")],
        reference_texts=["Doe J (2020). Tool. https://github.com/doe/tool. J."],
    )
    assert len(hits) == 1 and hits[0].url == "https://github.com/doe/tool"
    assert hits[0].label.endswith("(references)")
