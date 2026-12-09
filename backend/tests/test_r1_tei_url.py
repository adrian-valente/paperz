"""Tests for reference URL extraction from GROBID TEI (``paperz.parsing.tei``) and the
``raw_authors`` display form (``paperz.pipeline.references.display_authors``).

The URL of a ``biblStruct`` is the first http(s) URL of the element in document order: the
``target`` of a ``<ptr>`` or ``<ref type="url">`` (falling back to the ref's text), or an
``<idno type="URL">``. Non-http(s) targets (``mailto:``, ``ftp:``) are ignored. No live GROBID:
handwritten TEI snippets only.
"""

from paperz.parsing.tei import parse_tei
from paperz.pipeline.references import display_authors


def _tei(bibl_structs: str) -> str:
    return f"""<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Citing paper</title></titleStmt></fileDesc>
<profileDesc><abstract><p><s>We cite things.</s></p></abstract></profileDesc></teiHeader>
<text><body><div><head>1 Intro</head><p><s>Text.</s></p></div></body>
<back><listBibl>
{bibl_structs}
</listBibl></back>
</text></TEI>"""


def test_reference_url_from_ptr_target() -> None:
    doc = parse_tei(
        _tei(
            """<biblStruct xml:id="b0"><monogr>
  <title level="m" type="main">A study of things</title>
  <ptr target="https://github.com/google-research/bert"/>
  <idno type="arXiv">arXiv:1810.04805</idno>
</monogr></biblStruct>"""
        )
    )
    assert len(doc.references) == 1
    assert doc.references[0].url == "https://github.com/google-research/bert"
    # The arXiv idno is an identifier, not a URL.
    assert doc.references[0].arxiv_id == "1810.04805"


def test_reference_url_from_idno_type_url() -> None:
    doc = parse_tei(
        _tei(
            """<biblStruct xml:id="b0"><monogr>
  <title level="m" type="main">A study of things</title>
  <idno type="URL">https://example.org/papers/42</idno>
</monogr></biblStruct>"""
        )
    )
    assert doc.references[0].url == "https://example.org/papers/42"


def test_reference_url_from_ref_type_url_prefers_target_over_text() -> None:
    # GROBID keeps the PDF's line breaks inside the link text; the target holds the clean URL.
    doc = parse_tei(
        _tei(
            """<biblStruct xml:id="b0"><monogr>
  <title level="m" type="main">A study of things</title>
  <ref type="url" target="https://arxiv.org/abs/1706.03762">https://arxiv.org/ abs/1706.03762</ref>
</monogr></biblStruct>"""
        )
    )
    assert doc.references[0].url == "https://arxiv.org/abs/1706.03762"


def test_reference_url_from_ref_type_url_text_when_no_target() -> None:
    doc = parse_tei(
        _tei(
            """<biblStruct xml:id="b0"><monogr>
  <title level="m" type="main">A study of things</title>
  <ref type="url">https://example.org/x</ref>
</monogr></biblStruct>"""
        )
    )
    assert doc.references[0].url == "https://example.org/x"


def test_reference_url_first_http_url_in_document_order() -> None:
    doc = parse_tei(
        _tei(
            """<biblStruct xml:id="b0"><monogr>
  <title level="m" type="main">A study of things</title>
  <ptr target="https://first.example.org"/>
  <idno type="URL">https://second.example.org</idno>
</monogr></biblStruct>"""
        )
    )
    assert doc.references[0].url == "https://first.example.org"


def test_reference_url_none_when_only_non_http_targets() -> None:
    doc = parse_tei(
        _tei(
            """<biblStruct xml:id="b0"><monogr>
  <title level="m" type="main">A study of things</title>
  <ptr target="mailto:someone@example.org"/>
  <idno type="URL">ftp://not-http.example.org/x</idno>
  <ref type="url" target="#internal">internal</ref>
</monogr></biblStruct>
<biblStruct xml:id="b1"><monogr>
  <title level="m" type="main">Another study</title>
  <idno type="DOI">10.1234/x</idno>
</monogr></biblStruct>"""
        )
    )
    assert [r.url for r in doc.references] == [None, None]


def test_display_authors_forms() -> None:
    assert display_authors([]) is None
    assert display_authors(["Alec Radford"]) == "A. Radford"
    assert display_authors(["Alec Radford", "Jong Wook Kim"]) == "A. Radford, J. W. Kim"
    assert (
        display_authors(["Alec Radford", "Jong Wook Kim", "Ilya Sutskever"])
        == "A. Radford, J. W. Kim et al."
    )
    # A single-token name (a bare surname) is kept as-is.
    assert display_authors(["Le"]) == "Le"
    assert (
        display_authors(["V. Quoc Le", "Anna Goldie", "Denny Britz"])
        == "V. Q. Le, A. Goldie et al."
    )
