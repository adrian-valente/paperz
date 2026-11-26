"""Table-driven tests for ``paperz.pipeline.identifiers`` (T4a, design §6.1).

Pure-function tests: no network, no database, no fixtures.
"""

import pytest

from paperz.contracts.sources import Identifier, IdKind, UnresolvedUrl
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier

S2_HEX = "abcdef0123456789abcdef0123456789abcdef01"  # 40 hex chars
S2_HEX_UPPER = S2_HEX.upper()


def doi(value: str) -> Identifier:
    return Identifier(kind=IdKind.DOI, value=value)


def arxiv(value: str) -> Identifier:
    return Identifier(kind=IdKind.ARXIV, value=value)


def pmid(value: str) -> Identifier:
    return Identifier(kind=IdKind.PMID, value=value)


def pmcid(value: str) -> Identifier:
    return Identifier(kind=IdKind.PMCID, value=value)


def s2(value: str) -> Identifier:
    return Identifier(kind=IdKind.S2, value=value)


def unresolved(url: str) -> UnresolvedUrl:
    return UnresolvedUrl(url=url)


# (input, expected) — every entry is one pasted string.
CASES: list[tuple[str, Identifier | UnresolvedUrl]] = [
    # --- bare DOIs and doi: prefixes -------------------------------------------------
    ("10.1038/nature12345", doi("10.1038/nature12345")),
    ("10.1002/anie.201300123", doi("10.1002/anie.201300123")),
    ("10.1109/JPROC.2020.1234567", doi("10.1109/jproc.2020.1234567")),
    ("doi:10.1038/nature12345", doi("10.1038/nature12345")),
    ("DOI: 10.1038/nature12345", doi("10.1038/nature12345")),
    ("info:doi/10.1038/nature12345", doi("10.1038/nature12345")),
    ("  10.1038/nature12345  ", doi("10.1038/nature12345")),
    ('"10.1038/nature12345"', doi("10.1038/nature12345")),
    ("10.1038/nature12345.", doi("10.1038/nature12345")),
    # URL-encoded bare DOI (%2F is the encoded slash)
    ("10.1002%2Fanie.201300123", doi("10.1002/anie.201300123")),
    # --- doi.org URLs ----------------------------------------------------------------
    ("https://doi.org/10.1038/nature12345", doi("10.1038/nature12345")),
    ("http://dx.doi.org/10.1038/nature12345", doi("10.1038/nature12345")),
    ("doi.org/10.1038/nature12345", doi("10.1038/nature12345")),
    ("HTTPS://DOI.ORG/10.1038/NATURE12345", doi("10.1038/nature12345")),
    ("https://doi.org/10.1002%2Fanie.201300123", doi("10.1002/anie.201300123")),
    (
        "https://doi.org/10.1038/nature12345?utm_source=feed&utm_medium=rss",
        doi("10.1038/nature12345"),
    ),
    ("https://doi.org/10.1038/nature12345#ref-1", doi("10.1038/nature12345")),
    # --- bioRxiv/medRxiv DOIs (version suffix stripped) ------------------------------
    ("10.1101/2020.05.01.123456", doi("10.1101/2020.05.01.123456")),
    ("10.1101/2020.05.01.123456v2", doi("10.1101/2020.05.01.123456")),
    ("https://doi.org/10.1101/2020.05.01.123456v3", doi("10.1101/2020.05.01.123456")),
    # --- arXiv: bare ids, versions, old style ----------------------------------------
    ("2101.00001", arxiv("2101.00001")),
    ("2101.00001v2", arxiv("2101.00001")),
    ("0706.1234", arxiv("0706.1234")),
    ("arXiv:2101.00001", arxiv("2101.00001")),
    ("arXiv: 2101.00001v3", arxiv("2101.00001")),
    ("hep-th/9901001", arxiv("hep-th/9901001")),
    ("math.GT/0309136", arxiv("math.GT/0309136")),
    ("math.GT/0309136v2", arxiv("math.GT/0309136")),
    # --- arXiv URLs ------------------------------------------------------------------
    ("https://arxiv.org/abs/2101.00001", arxiv("2101.00001")),
    ("https://arxiv.org/abs/2101.00001v2", arxiv("2101.00001")),
    ("https://arxiv.org/pdf/2101.00001", arxiv("2101.00001")),
    ("https://arxiv.org/pdf/2101.00001.pdf", arxiv("2101.00001")),
    ("https://arxiv.org/pdf/2101.00001v2.pdf?download=1", arxiv("2101.00001")),
    ("https://arxiv.org/abs/hep-th/9901001", arxiv("hep-th/9901001")),
    ("http://export.arxiv.org/abs/2101.00001v2", arxiv("2101.00001")),
    ("https://ar5iv.labs.arxiv.org/html/2101.00001", arxiv("2101.00001")),
    ("arxiv.org/abs/2101.00001", arxiv("2101.00001")),
    # --- bioRxiv/medRxiv content URLs -------------------------------------------------
    ("https://www.biorxiv.org/content/10.1101/2020.05.01.123456", doi("10.1101/2020.05.01.123456")),
    (
        "https://www.biorxiv.org/content/10.1101/2020.05.01.123456v2",
        doi("10.1101/2020.05.01.123456"),
    ),
    (
        "https://www.biorxiv.org/content/10.1101/2020.05.01.123456v2.full",
        doi("10.1101/2020.05.01.123456"),
    ),
    (
        "https://www.biorxiv.org/content/10.1101/2020.05.01.123456v2.full.pdf",
        doi("10.1101/2020.05.01.123456"),
    ),
    (
        "https://www.medrxiv.org/content/10.1101/2021.06.01.21258106v1",
        doi("10.1101/2021.06.01.21258106"),
    ),
    ("https://www.biorxiv.org/content/early/2018/01/01/123456", doi("10.1101/123456")),
    (
        "https://www.biorxiv.org/content/biorxiv/early/2019/12/11/234567.full",
        doi("10.1101/234567"),
    ),
    # --- PubMed / PMC -----------------------------------------------------------------
    ("12345678", pmid("12345678")),
    ("PMID: 12345678", pmid("12345678")),
    ("pmid:12345678", pmid("12345678")),
    ("https://pubmed.ncbi.nlm.nih.gov/12345678/", pmid("12345678")),
    ("https://pubmed.ncbi.nlm.nih.gov/12345678/?format=pubmed", pmid("12345678")),
    ("https://www.ncbi.nlm.nih.gov/pubmed/12345678?dopt=Abstract", pmid("12345678")),
    ("PMC1234567", pmcid("PMC1234567")),
    ("pmc1234567", pmcid("PMC1234567")),
    ("PMCID: PMC1234567", pmcid("PMC1234567")),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567/", pmcid("PMC1234567")),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/bin/paper.pdf", pmcid("PMC1234567")),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567?report=printable", pmcid("PMC1234567")),
    # --- Semantic Scholar --------------------------------------------------------------
    (S2_HEX, s2(S2_HEX)),
    (S2_HEX_UPPER, s2(S2_HEX)),
    (f"https://www.semanticscholar.org/paper/{S2_HEX}", s2(S2_HEX)),
    (f"https://www.semanticscholar.org/paper/{S2_HEX_UPPER}/some-title-slug", s2(S2_HEX)),
    (
        f"https://api.semanticscholar.org/graph/v1/paper/{S2_HEX}?fields=title,authors",
        s2(S2_HEX),
    ),
    # --- any other URL is unresolved (T4b fetches its citation_* meta tags) ------------
    (
        "https://www.nature.com/articles/s41586-021-03819-2",
        unresolved("https://www.nature.com/articles/s41586-021-03819-2"),
    ),
    (
        "https://link.springer.com/article/10.1038/s41586-020-2649-2",
        unresolved("https://link.springer.com/article/10.1038/s41586-020-2649-2"),
    ),
    (
        "https://ieeexplore.ieee.org/document/9123456",
        unresolved("https://ieeexplore.ieee.org/document/9123456"),
    ),
    ("https://example.com/some/paper", unresolved("https://example.com/some/paper")),
    (
        "https://en.wikipedia.org/wiki/Digital_object_identifier",
        unresolved("https://en.wikipedia.org/wiki/Digital_object_identifier"),
    ),
    ("ftp://files.example.com/paper.pdf", unresolved("ftp://files.example.com/paper.pdf")),
]

# Inputs that are neither an identifier nor a URL.
BAD_CASES: list[str] = [
    "",
    "   ",
    "hello world",
    "not-a-doi",
    "10./abc",
    "10.12345678901/x",  # registrant code too long
    "10.1038/nature12345 extra",  # internal whitespace
    "doi:",
    "arxiv:",
    "https://",  # no host
    "https://doi.org/",  # doi.org URL without a DOI
    "https://arxiv.org/",  # arXiv URL without an id
    "https://arxiv.org/list/cs/recent",  # arXiv URL that is not a paper
    "arxiv.org/abs/",  # missing id
    "https://pubmed.ncbi.nlm.nih.gov/?term=cancer",  # search URL, not a paper
    "https://www.semanticscholar.org/",  # S2 URL without a paper id
    "12345678901234567890",  # too many digits for a PMID
    "hep-th/990100",  # old-style arXiv id with 6 digits
    "2101.000012",  # new-style arXiv id with 6 digits
]


@pytest.mark.parametrize(
    ("raw", "expected"),
    CASES,
    ids=[f"{index}: {raw[:72]}" for index, (raw, _) in enumerate(CASES)],
)
def test_parse_identifier(raw: str, expected: Identifier | UnresolvedUrl) -> None:
    assert parse_identifier(raw) == expected


@pytest.mark.parametrize(
    "raw",
    BAD_CASES,
    ids=[f"{index}: {raw[:72]}" for index, raw in enumerate(BAD_CASES)],
)
def test_parse_identifier_rejects_malformed_input(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


def test_invalid_identifier_is_a_value_error() -> None:
    assert issubclass(InvalidIdentifier, ValueError)
    with pytest.raises(ValueError, match="not a valid DOI"):
        parse_identifier("10./abc")


def test_error_message_names_the_input() -> None:
    with pytest.raises(InvalidIdentifier, match="hello world"):
        parse_identifier("hello world")


def test_identifiers_are_normalized_contract_models() -> None:
    identifier = parse_identifier("HTTPS://ARXIV.ORG/ABS/2101.00001V2")
    assert identifier == Identifier(kind=IdKind.ARXIV, value="2101.00001")
    assert str(identifier) == "arxiv:2101.00001"
    unresolved_result = parse_identifier("https://www.nature.com/articles/s41586-021-03819-2")
    assert isinstance(unresolved_result, UnresolvedUrl)
    assert not isinstance(unresolved_result, Identifier)
