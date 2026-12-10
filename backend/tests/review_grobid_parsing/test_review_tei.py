"""Review tests for ``paperz.parsing.tei`` / ``paperz.parsing.sections`` .

Each test states an expectation derived from the task spec / contracts / real GROBID output;
some currently FAIL against the implementation (that failure is the finding), the rest are
regression guards for behavior that is already correct (entity bombs, XXE, deep nesting).
"""

import pytest
from lxml import etree

from paperz.contracts.domain import SectionKind
from paperz.parsing.sections import classify_heading, is_fragment_head
from paperz.parsing.tei import _norm_text, parse_tei
from tests.grobid_fixture_support import grobid_params, load_tei

FIXTURE_NAMES = grobid_params()
T = "{http://www.tei-c.org/ns/1.0}"


def load_fixture(name: str) -> tuple[str, etree._Element]:
    tei = load_tei(name)
    return tei, etree.fromstring(tei.encode("utf-8"))


def _nearest(el: etree._Element, name: str) -> etree._Element | None:
    cur = el.getparent()
    while cur is not None:
        if cur.tag == T + name:
            return cur
        cur = cur.getparent()
    return None


# --- 1. No body text may be silently dropped -----------------------------------


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_no_body_sentence_is_dropped(name: str) -> None:
    """Every <s> in <text> outside the reference list must appear in some section's text.

    GROBID emits footnotes as <note> directly under <body> (no wrapping <div>); the parser
    only collects sentences whose nearest div ancestor is a section div, so those sentences
    are currently lost from every section (and from the chunks built on sections).
    """
    tei, root = load_fixture(name)
    doc = parse_tei(tei)
    texts = [s.text for s in doc.sections] + [doc.abstract or ""]
    text_el = root.find(T + "text")
    assert text_el is not None
    lost: list[str] = []
    for s in text_el.iter(T + "s"):
        if _nearest(s, "listBibl") is not None:
            continue
        # Same text rules as the parser (URL refs read as their target), so a sentence counts as
        # kept when the parser kept it, whatever its link text looked like.
        t = _norm_text(s)
        if t and not any(t in st for st in texts):
            lost.append(t[:80])
    assert not lost, f"{len(lost)} sentences dropped, e.g. {lost[:3]}"


# --- 2. The fragment-head heuristic must not fold real headings ------------------


@pytest.mark.private_fixtures
def test_cell_fixture_keeps_lowercase_methods_heading() -> None:
    """The Cell fixture has a real STAR "METHOD DETAILS" subsection headed
    "scRNA-seq data analysis" (lowercase). It classifies as methods, so it must be a
    section, not folded into the previous one."""
    tei, _ = load_fixture("cell_2019_ms4a3_fate_mapping")
    doc = parse_tei(tei)
    headings = [s.heading for s in doc.sections]
    assert "scRNA-seq data analysis" in headings, (
        "real methods subsection folded away as a 'fragment head'"
    )
    sec = next(s for s in doc.sections if s.heading == "scRNA-seq data analysis")
    assert sec.kind == SectionKind.METHODS


def test_immunity_fixture_keeps_star_methods_subsections() -> None:
    """The public STAR fixture (Immunity 2022, CC BY) has "METHOD DETAILS" subsections such as
    "Bulk and single cell RNA-seq analysis". They classify as methods, so they must be
    sections, not folded into the previous one."""
    tei, _ = load_fixture("immunity_2022_resident_memory_b")
    doc = parse_tei(tei)
    headings = [s.heading for s in doc.sections]
    assert "Bulk and single cell RNA-seq analysis" in headings, (
        "real methods subsection folded away as a 'fragment head'"
    )
    sec = next(s for s in doc.sections if s.heading == "Bulk and single cell RNA-seq analysis")
    assert sec.kind == SectionKind.METHODS
    method_details = next(
        s for s in doc.sections if s.heading and s.heading.startswith("METHOD DETAILS")
    )
    assert method_details.kind == SectionKind.METHODS


@pytest.mark.parametrize(
    "heading",
    [
        "scRNA-seq data analysis",  # real head in the Cell fixture
        "data availability",  # lowercase variant journals/preprints use; artifact pass reads it
        "code availability",
        "qRT-PCR analysis",  # lowercase method subsection
    ],
)
def test_real_lowercase_headings_are_not_fragments(heading: str) -> None:
    assert classify_heading(heading) != SectionKind.OTHER  # sanity: it is a meaningful head
    assert not is_fragment_head(heading, None), f"real heading {heading!r} would be folded"


SNIPPET_LOWERCASE_HEAD = """<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc><titleStmt><title type="main">T</title></titleStmt></fileDesc>
    <profileDesc><abstract><div><p>
      <s coords="1,1,1,9,9">Abstract text.</s>
    </p></div></abstract></profileDesc>
  </teiHeader>
  <text><body>
    <div><head n="1">Introduction</head>
      <p><s coords="1,1,2,9,9">Intro sentence.</s></p></div>
    <div><head>data availability</head>
      <p><s coords="2,1,2,9,9">Data are on Zenodo.</s></p></div>
    <div><head>scRNA-seq data analysis</head>
      <p><s coords="2,1,3,9,9">We analyzed counts.</s></p></div>
  </body>
  <back><div><listBibl>
    <biblStruct xml:id="b0"><analytic><title>R</title></analytic></biblStruct>
  </listBibl></div></back>
  </text>
</TEI>
"""


def test_lowercase_real_heads_become_sections_end_to_end() -> None:
    doc = parse_tei(SNIPPET_LOWERCASE_HEAD)
    headings = [s.heading for s in doc.sections]
    assert "data availability" in headings
    assert "scRNA-seq data analysis" in headings
    kinds = {s.heading: s.kind for s in doc.sections}
    assert kinds["data availability"] == SectionKind.DATA_AVAILABILITY
    assert kinds["scRNA-seq data analysis"] == SectionKind.METHODS


# --- 3. Abstract mentions map to ordinal 0 even without an inner <div> ----------


SNIPPET_ABSTRACT_NO_DIV = """<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title type="main">T</title></titleStmt></fileDesc>
    <profileDesc><abstract><p>
      <s coords="1,1,1,9,9">We cite
        <ref type="bibr" target="#b0" coords="1,2,1,2,2">[1]</ref> here.</s>
    </p></abstract></profileDesc>
  </teiHeader>
  <text><body><div><head n="1">Introduction</head>
    <p><s coords="1,1,2,9,9">Body.</s></p></div></body>
    <back><div><listBibl>
      <biblStruct xml:id="b0"><analytic><title>R</title></analytic></biblStruct>
    </listBibl></div></back>
  </text>
</TEI>
"""


def test_abstract_mention_ordinal_0_without_inner_div() -> None:
    """GROBID sometimes emits <abstract><p><s>... without a <div>; the citation in the
    abstract must still map to section ordinal 0 (the abstract section)."""
    doc = parse_tei(SNIPPET_ABSTRACT_NO_DIV)
    assert doc.sections[0].kind == SectionKind.ABSTRACT
    m = next(m for m in doc.mentions if m.reference_key == "b0")
    assert m.section_ordinal == 0
    assert m.section_kind == SectionKind.ABSTRACT


# --- 4. Identifier normalization must match pipeline.identifiers ------------------


SNIPPET_IDNO = """<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title type="main">T</title></titleStmt></fileDesc></teiHeader>
  <text><body><div><head n="1">Intro</head><p><s>x</s></p></div></body>
  <back><div><listBibl>
    <biblStruct xml:id="b0"><analytic><title>Versioned biorxiv</title>
      <idno type="DOI">10.1101/2020.04.28.066217v2</idno></analytic></biblStruct>
    <biblStruct xml:id="b1"><analytic><title>Percent-encoded DOI</title>
      <idno type="DOI">10.1038%2Fs41586-020-2797-9</idno></analytic></biblStruct>
    <biblStruct xml:id="b2"><analytic><title>Untyped DOI idno</title>
      <idno>10.1038/s41586-020-2797-9</idno></analytic></biblStruct>
  </listBibl></div></back></text>
</TEI>
"""


def test_doi_normalization_matches_pipeline_identifiers() -> None:
    """``pipeline.identifiers`` is the codebase's canonical DOI normalization: percent-decoded,
    and bioRxiv/medRxiv (10.1101/) DOIs lose their vN suffix. T20 matches GROBID references
    by DOI, so the parser must produce the same form."""
    from paperz.contracts.sources import Identifier
    from paperz.pipeline.identifiers import parse_identifier

    doc = parse_tei(SNIPPET_IDNO)
    by_key = {r.key: r for r in doc.references}
    for key, raw in [
        ("b0", "10.1101/2020.04.28.066217v2"),
        ("b1", "10.1038%2Fs41586-020-2797-9"),
    ]:
        canonical = parse_identifier(raw)
        assert isinstance(canonical, Identifier) and canonical.kind.value == "doi"
        assert by_key[key].doi == canonical.value, (
            f"{key}: parser produced {by_key[key].doi!r}, canonical is {canonical.value!r}"
        )


def test_untyped_idno_that_is_a_doi_is_captured() -> None:
    """An <idno> without a type attribute that is DOI-shaped must set ``doi`` (GROBID emits
    untyped idnos); currently it is only tried as arXiv and dropped."""
    doc = parse_tei(SNIPPET_IDNO)
    b2 = next(r for r in doc.references if r.key == "b2")
    assert b2.doi == "10.1038/s41586-020-2797-9"


# --- 5. Robustness against hostile/malformed XML (regression guards) --------------


def test_billion_laughs_rejected() -> None:
    parts = [
        '<?xml version="1.0"?><!DOCTYPE TEI [',
        '<!ENTITY e0 "' + "a" * 80 + '">',
    ]
    for i in range(1, 10):
        parts.append(f'<!ENTITY e{i} "' + f"&e{i - 1};" * 10 + '">')
    parts.append(
        ']><TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><div><head>x</head>'
        "<p><s>&e9;</s></p></div></body></text></TEI>"
    )
    with pytest.raises(ValueError, match="invalid TEI XML"):
        parse_tei("".join(parts))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://169.254.169.254/latest/meta-data"])
def test_external_entity_not_resolved(url: str) -> None:
    tei = (
        '<?xml version="1.0"?><!DOCTYPE TEI [<!ENTITY xxe SYSTEM "' + url + '">]>'
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><div><head>x</head>'
        "<p><s>&xxe;</s></p></div></body></text></TEI>"
    )
    with pytest.raises(ValueError, match="invalid TEI XML"):
        parse_tei(tei)


def test_deep_nesting_rejected_not_crashed() -> None:
    tei = (
        '<?xml version="1.0"?><TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body>'
        + "<div>" * 300
        + "<p><s>hi</s></p>"
        + "</div>" * 300
        + "</body></text></TEI>"
    )
    with pytest.raises(ValueError, match="invalid TEI XML"):
        parse_tei(tei)


@pytest.mark.parametrize("bad", ["", "   ", "<TEI><text><body><div>oops"])
def test_malformed_input_raises_value_error(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid TEI XML"):
        parse_tei(bad)


# --- 6. Well-formed XML that is not TEI must not become an empty paper ------------


def test_non_tei_xml_raises_instead_of_empty_document() -> None:
    """A 200 body that is well-formed XML but not TEI (proxy error page, HTML) currently
    parses to an empty ParsedDocument with no error — the parse step would store a paper
    with zero sections/references. The client only checks the first char is '<'."""
    with pytest.raises(ValueError):
        parse_tei("<html><body><p>Bad gateway</p></body></html>")
    with pytest.raises(ValueError):
        parse_tei('<error code="500">internal</error>')


def test_prefixed_tei_namespace_still_parses() -> None:
    """TEI with a prefixed namespace (<tei:TEI xmlns:tei=...>) instead of a default one is
    still TEI; the parser should find it by local name, not silently return an empty doc."""
    tei = (
        '<?xml version="1.0"?><tei:TEI xmlns:tei="http://www.tei-c.org/ns/1.0">'
        '<tei:text><tei:body><tei:div><tei:head n="1">Intro</tei:head>'
        '<tei:p><tei:s>hello <tei:ref type="bibr" target="#b0">[1]</tei:ref></tei:s></tei:p>'
        "</tei:div></tei:body></tei:text>"
        '<tei:back><tei:div><tei:listBibl><tei:biblStruct xml:id="b0">'
        "<tei:analytic><tei:title>R</tei:title></tei:analytic>"
        "</tei:biblStruct></tei:listBibl></tei:div></tei:back></tei:TEI>"
    )
    doc = parse_tei(tei)
    assert len(doc.sections) == 1 and doc.sections[0].heading == "Intro"
    assert len(doc.references) == 1 and len(doc.mentions) == 1
