"""Unit tests: identifier validation and the TEI parser dropping invalid identifiers
(``paperz.references.identifiers``, ``paperz.parsing.tei``)."""

import pytest

from paperz.contracts.sources import ExternalIds
from paperz.parsing.tei import parse_tei
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier
from paperz.references.identifiers import (
    extract_external_ids,
    is_valid_arxiv_id,
    is_valid_doi,
    normalize_arxiv_value,
    normalize_doi_value,
    sanitize_external_ids,
)

# --- DOI validation (the task's rule: ^10\.\d{4,9}/\S+$ after normalization) -----------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("10.1038/s41586-020-2797-9", "10.1038/s41586-020-2797-9"),
        ("10.48550/arXiv.1611.01989", "10.48550/arxiv.1611.01989"),
        ("https://doi.org/10.1145/3788853.3801612", "10.1145/3788853.3801612"),
        ("doi:10.1109/CVPR.2017.121", "10.1109/cvpr.2017.121"),
        ("10.1101/2020.05.01.123456v2", "10.1101/2020.05.01.123456"),  # bioRxiv version stripped
        ("10.1101/2020.05.01.123456", "10.1101/2020.05.01.123456"),
        ("<0.0010.01028/35/7", None),  # a table number read as a DOI
        ("<0.0010.00248/39/210.77[0.59,1.05]0.050/<0.001-1.7(0.394", None),
        ("codex†+8.0[+2.8,+13.5]0.0010.03940/35/330.26[0.19,0.37]", None),
        ("10.1/x", None),  # registrant code too short (the rule is 4-9 digits)
        ("not a doi", None),
        ("", None),
    ],
)
def test_normalize_doi_value(value: str, expected: str | None) -> None:
    assert normalize_doi_value(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2101.00001", "2101.00001"),
        ("2101.00001v3", "2101.00001"),
        ("arXiv:2101.00001", "2101.00001"),
        ("CoRR abs/1906.04908", "1906.04908"),
        ("hep-th/9901001", "hep-th/9901001"),
        ("math.GT/0309136", "math.GT/0309136"),
        ("2101.00001 [cs.CL]", "2101.00001"),
        ("1909.12345", "1909.12345"),
        ("arXiv:1234.567", None),  # too few digits after the dot
        ("12345", None),
        ("garbage", None),
    ],
)
def test_normalize_arxiv_value(value: str, expected: str | None) -> None:
    assert normalize_arxiv_value(value) == expected


def test_is_valid_helpers() -> None:
    assert is_valid_doi("10.1038/x")
    assert not is_valid_doi("<0.0010.01028/35/7")
    assert not is_valid_doi(None)
    assert is_valid_arxiv_id("2101.00001")
    assert is_valid_arxiv_id("hep-th/9901001")
    assert not is_valid_arxiv_id("2101.1")
    assert not is_valid_arxiv_id(None)


def test_sanitize_external_ids_drops_invalid() -> None:
    sanitized = sanitize_external_ids(
        ExternalIds(
            doi="<0.0010.01028/35/7",
            arxiv_id="not-an-arxiv",
            s2_id="bca4f93228b896737fca503721cf09a2b611270e",
            pmid="12345678",
            pmcid="PMC1234567",
        )
    )
    assert sanitized.doi is None
    assert sanitized.arxiv_id is None
    assert sanitized.s2_id == "bca4f93228b896737fca503721cf09a2b611270e"
    assert sanitized.pmid == "12345678"
    assert sanitized.pmcid == "PMC1234567"
    # a valid DOI survives
    assert sanitize_external_ids(ExternalIds(doi="10.1038/x")).doi == "10.1038/x"


def test_parse_identifier_unchanged_for_user_input() -> None:
    # the user-pasted-input parser keeps its own (2-9 digit) rule; R6's stricter rule applies to
    # GROBID-extracted identifiers
    assert str(parse_identifier("10.12/x")) == "doi:10.12/x"
    with pytest.raises(InvalidIdentifier):
        parse_identifier("definitely not an id")


# --- the TEI parser drops invalid identifiers -------------------------------------------------

_TEI_WITH_IDNO = """\
<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title type="main">T</title></titleStmt></fileDesc></teiHeader>
  <text><body><div><head>Refs</head>
  <listBibl>
    <biblStruct xml:id="b0"><monogr><title>A real paper</title>
      <idno type="DOI">10.1038/s41586-020-2797-9</idno></monogr></biblStruct>
    <biblStruct xml:id="b1"><monogr><title>Table junk</title>
      <idno type="DOI">&lt;0.0010.01028/35/7</idno></monogr></biblStruct>
    <biblStruct xml:id="b2"><monogr><title>Arxiv ref</title>
      <idno type="arXiv">arXiv:2101.00001v2</idno></monogr></biblStruct>
    <biblStruct xml:id="b3"><monogr><title>Bad arxiv</title>
      <idno type="arXiv">arXiv:12.34</idno></monogr></biblStruct>
  </listBibl></div></body></text>
</TEI>
"""


def test_parse_tei_drops_invalid_identifiers() -> None:
    doc = parse_tei(_TEI_WITH_IDNO)
    refs = {r.key: r for r in doc.references}
    assert refs["b0"].doi == "10.1038/s41586-020-2797-9"
    assert refs["b1"].doi is None  # table number read as a DOI: dropped
    assert refs["b2"].arxiv_id == "2101.00001"
    assert refs["b3"].arxiv_id is None  # invalid arXiv id: dropped


def test_no_stub_from_invalid_identifier_backstop() -> None:
    """The stub-creation path refuses invalid identifiers: ``_ref_source_paper`` sanitizes, so
    a reference whose only id was junk gets an empty id set and takes the raw path."""
    from paperz.contracts.parsing import ParsedReference
    from paperz.pipeline.references import _ref_source_paper

    ref = ParsedReference(key="b1", title="Table junk", doi="<0.0010.01028/35/7")
    source_paper = _ref_source_paper(ref)
    assert source_paper.ids.is_empty()


# --- extraction from a raw reference's link and text (R1) ---------------------------------


@pytest.mark.parametrize(
    "raw_url,raw_reference,raw_venue,expected",
    [
        # arXiv URLs: abs and pdf, new and old ids, version dropped, www./uppercase variants
        ("https://arxiv.org/abs/2101.00001", None, None, ExternalIds(arxiv_id="2101.00001")),
        ("https://arxiv.org/abs/2101.00001v2", None, None, ExternalIds(arxiv_id="2101.00001")),
        (
            "https://arxiv.org/pdf/hep-th/9901001.pdf",
            None,
            None,
            ExternalIds(arxiv_id="hep-th/9901001"),
        ),
        ("https://arxiv.org/pdf/2401.12345", None, None, ExternalIds(arxiv_id="2401.12345")),
        ("http://www.arxiv.org/abs/2101.00001", None, None, ExternalIds(arxiv_id="2101.00001")),
        ("HTTPS://ARXIV.ORG/ABS/2101.00001", None, None, ExternalIds(arxiv_id="2101.00001")),
        ("https://export.arxiv.org/abs/2101.00001", None, None, ExternalIds(arxiv_id="2101.00001")),
        # arXiv in text
        (None, "arXiv:2101.00001", None, ExternalIds(arxiv_id="2101.00001")),
        (None, "arXiv preprint arXiv:2101.00001", None, ExternalIds(arxiv_id="2101.00001")),
        (None, "CoRR abs/hep-th/9901001", None, ExternalIds(arxiv_id="hep-th/9901001")),
        (None, "see arxiv:2101.00001v3.", None, ExternalIds(arxiv_id="2101.00001")),
        (None, "arXiv: math.GT/0309136", None, ExternalIds(arxiv_id="math.GT/0309136")),
        # DOI URLs
        (
            "https://doi.org/10.1038/s41586-020-2797-9",
            None,
            None,
            ExternalIds(doi="10.1038/s41586-020-2797-9"),
        ),
        (
            "http://dx.doi.org/10.1109/CVPR.2017.121",
            None,
            None,
            ExternalIds(doi="10.1109/cvpr.2017.121"),
        ),
        (
            "https://www.doi.org/10.1145/3442188.3445922",
            None,
            None,
            ExternalIds(doi="10.1145/3442188.3445922"),
        ),
        # DOI in text, trailing punctuation stripped
        (None, "doi:10.1038/nature12373.", None, ExternalIds(doi="10.1038/nature12373")),
        (None, "DOI 10.1145/3442188.3445922,", None, ExternalIds(doi="10.1145/3442188.3445922")),
        (
            None,
            "https://doi.org/10.1038/nature12373 in the text",
            None,
            ExternalIds(doi="10.1038/nature12373"),
        ),
        (
            None,
            None,
            "doi:10.1101/2020.05.01.123456v2",
            ExternalIds(doi="10.1101/2020.05.01.123456"),
        ),
        # publisher URLs embedding a DOI
        (
            "https://dl.acm.org/doi/10.1145/3442188.3445922",
            None,
            None,
            ExternalIds(doi="10.1145/3442188.3445922"),
        ),
        (
            "https://link.springer.com/article/10.1007/s00146-020-00999-5",
            None,
            None,
            ExternalIds(doi="10.1007/s00146-020-00999-5"),
        ),
        (
            "https://www.sciencedirect.com/science/article/pii/S0092867420301056?via%3Dihub",
            None,
            None,
            ExternalIds(),
        ),  # a PII is not a DOI
        # PMID / PMCID URLs
        ("https://pubmed.ncbi.nlm.nih.gov/12345678/", None, None, ExternalIds(pmid="12345678")),
        ("https://www.ncbi.nlm.nih.gov/pubmed/12345678", None, None, ExternalIds(pmid="12345678")),
        (
            "https://pmc.ncbi.nlm.nih.gov/articles/PMC4221872/",
            None,
            None,
            ExternalIds(pmcid="PMC4221872"),
        ),
        (
            "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4221872",
            None,
            None,
            ExternalIds(pmcid="PMC4221872"),
        ),
        # combinations
        (
            "https://arxiv.org/abs/2101.00001",
            "Doe, J. Some title. doi:10.5555/test. (2021).",
            None,
            ExternalIds(doi="10.5555/test", arxiv_id="2101.00001"),
        ),
        # ambiguous: two different values of one kind -> that kind is unknown
        (
            "https://doi.org/10.5555/one",
            "https://doi.org/10.5555/two",
            None,
            ExternalIds(),
        ),
        (
            None,
            "arXiv:2101.00001 and arXiv:2101.00002",
            None,
            ExternalIds(),
        ),
        # nothing
        (None, "Doe, J. Some title. (2021).", None, ExternalIds()),
        (None, None, None, ExternalIds()),
        ("https://github.com/example-org/repo", None, None, ExternalIds()),
    ],
)
def test_extract_external_ids(
    raw_url: str | None, raw_reference: str | None, raw_venue: str | None, expected: ExternalIds
) -> None:
    assert extract_external_ids(raw_url, raw_reference, raw_venue) == expected


def test_extract_external_ids_ignores_invalid_values() -> None:
    # A table number read as a DOI in the text is not an identifier.
    ids = extract_external_ids(None, "Row 12. <0.0010.01028/35/7> stuff", None)
    assert ids == ExternalIds()
    # A DOI-shaped but invalid prefix (registrant too short) is dropped.
    ids = extract_external_ids(None, "doi:10.1/x", None)
    assert ids == ExternalIds()
