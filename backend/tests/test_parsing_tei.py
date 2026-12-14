"""Tests for ``paperz.parsing.tei.parse_tei`` .

The big case is the recorded GROBID 0.9.1-crf output for BERT (the ACL Anthology copy, NAACL 2019
N19-1423, CC BY 4.0) with exactly the production request options —
``tests/fixtures/grobid/acl_n19_1423_bert.tei.xml``; the arXiv 1810.04805 recording is private
(``tests/fixtures_private/grobid/``) and gets its own test below. The rest are small handwritten
TEI snippets covering the variety the recorder will produce: numeric ranges (``[3-5]`` with
hyphen, en dash or em dash, expanded targets or left unexpanded), author-year refs without
target, missing/unnumbered heads, refs without coords, nested divs, id-less biblStruct,
identifier normalization. No live GROBID anywhere.
"""

import pytest

from paperz.contracts.domain import SectionKind
from paperz.parsing.tei import coords_pages, expand_targets, first_page, parse_tei
from tests.grobid_fixture_support import load_tei

BERT_TEI = load_tei("acl_n19_1423_bert")

EN_DASH = "\u2013"  # the dash GROBID leaves in unexpanded ranges such as [3<en dash>5]
EM_DASH = "\u2014"


# --- the recorded BERT fixture (ACL Anthology copy) -------------------------------------------


def test_bert_title_abstract_version() -> None:
    doc = parse_tei(BERT_TEI)
    assert doc.title == (
        "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding"
    )
    assert doc.grobid_version == "0.9.1"
    assert doc.abstract is not None and "Bidirectional Encoder Representations" in doc.abstract


def test_bert_sections_kinds_and_pages() -> None:
    doc = parse_tei(BERT_TEI)
    sections = {s.heading: s for s in doc.sections if s.heading}
    assert sections["Introduction"].kind == SectionKind.INTRO
    assert sections["Introduction"].number == "1"
    assert sections["Related Work"].kind == SectionKind.INTRO  # documented decision
    assert sections["Pre-training BERT"].kind == SectionKind.METHODS
    assert sections["Experiments"].kind == SectionKind.RESULTS
    assert sections["Ablation Studies"].kind == SectionKind.RESULTS
    assert sections["Conclusion"].kind == SectionKind.CONCLUSION
    # Unnumbered, odd headings still become sections.
    assert sections["LTR & No NSP:"].kind == SectionKind.OTHER
    assert sections["LTR & No NSP:"].number is None
    # The abstract is section 0.
    abstract = doc.sections[0]
    assert abstract.kind == SectionKind.ABSTRACT and abstract.ordinal == 0
    assert abstract.text == doc.abstract
    # Ordinals are sequential; pages come from coords.
    assert [s.ordinal for s in doc.sections] == list(range(len(doc.sections)))
    intro = sections["Introduction"]
    assert (intro.page_from, intro.page_to) == (1, 2)
    assert all(
        s.page_from is None or s.page_from <= (s.page_to or s.page_from) for s in doc.sections
    )
    # Section text does not leak nested subsection text (the appendix divs nest: the parent
    # must not contain the child's sentences).
    parent = sections.get("A Additional Details for BERT")
    assert parent is not None
    child = sections.get("Masked LM and the Masking Procedure")
    assert child is not None and child.text not in parent.text


def test_bert_references() -> None:
    doc = parse_tei(BERT_TEI)
    assert len(doc.references) == 55  # the PDF's reference list
    assert [r.key for r in doc.references] == [f"b{i}" for i in range(55)]
    b7 = next(r for r in doc.references if r.key == "b7")
    assert b7.title == (
        "Semeval-2017 task 1: Semantic textual similarity multilingual and crosslingual "
        "focused evaluation"
    )
    assert b7.authors[:3] == ["Daniel Cer", "Mona Diab", "Eneko Agirre"]
    assert b7.year == 2017
    assert b7.venue == "Proceedings of the 11th International Workshop on Semantic Evaluation"
    assert b7.doi == "10.18653/v1/s17-2001"  # lowercased
    assert sum(1 for r in doc.references if r.doi) >= 1
    assert sum(1 for r in doc.references if r.arxiv_id) >= 1
    # A reference with an arXiv idno: normalized to the bare id (no version suffix).
    with_arxiv = next(r for r in doc.references if r.arxiv_id)
    assert with_arxiv.arxiv_id is not None
    assert "v" not in with_arxiv.arxiv_id.rsplit(".", 1)[-1]


def test_bert_mentions() -> None:
    doc = parse_tei(BERT_TEI)
    # One mention per bibr ref that has a target (author-year refs GROBID could not link are
    # dropped): the fixture has 92 bibr refs, 15 without target.
    assert len(doc.mentions) == 77
    keys = {m.reference_key for m in doc.mentions}
    assert keys <= {r.key for r in doc.references}
    assert len(keys) == 47  # distinct cited references
    # A known mention: Radford et al. 2018 (b36) is cited in the abstract (page 1) and in the
    # introduction.
    abstract_mentions = [
        m for m in doc.mentions if m.reference_key == "b36" and m.section_ordinal == 0
    ]
    assert len(abstract_mentions) == 1
    assert abstract_mentions[0].section_kind == SectionKind.ABSTRACT
    assert abstract_mentions[0].page == 1
    assert "Peters et al., 2018a" in abstract_mentions[0].sentence
    intro = next(s for s in doc.sections if s.heading == "Introduction")
    intro_mentions = [m for m in doc.mentions if m.section_ordinal == intro.ordinal]
    assert intro_mentions
    assert all(m.section_kind == SectionKind.INTRO for m in intro_mentions)
    pages = [m.page for m in doc.mentions if m.page is not None]
    assert all(1 <= page <= 15 for page in pages)
    # Every mention points at a real section ordinal.
    assert all(
        m.section_ordinal is None or 0 <= m.section_ordinal < len(doc.sections)
        for m in doc.mentions
    )


@pytest.mark.private_fixtures
def test_arxiv_bert_recording_parses_like_the_public_copy() -> None:
    """The arXiv 1810.04805 recording (private: the arXiv licence grants no redistribution right)
    parses to the same shape as the public ACL Anthology copy used above."""
    doc = parse_tei(load_tei("bert_arxiv_1810.04805"))
    assert doc.title == (
        "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding"
    )
    assert doc.grobid_version == "0.9.1"
    assert len(doc.references) == 55
    assert len(doc.mentions) == 77
    assert len({m.reference_key for m in doc.mentions}) == 47
    pages = [m.page for m in doc.mentions if m.page is not None]
    assert all(1 <= page <= 16 for page in pages)


# --- handwritten snippets ---------------------------------------------------------

SNIPPET = f"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc><titleStmt><title level="a" type="main">Widget Study</title></titleStmt></fileDesc>
    <encodingDesc><appInfo><application version="0.9.1" ident="GROBID"/></appInfo></encodingDesc>
    <profileDesc><abstract><div><p>
      <s coords="1,10,10,100,10">We study widgets
        <ref type="bibr" target="#b0" coords="1,50,10,10,10">(Widget, 2020)</ref>.</s>
    </p></div></abstract></profileDesc>
  </teiHeader>
  <text><body>
    <div>
      <head n="1" coords="1,1,1,50,10">Introduction</head>
      <p><s coords="1,1,20,200,10">Widgets are great
        <ref type="bibr" target="#b0" coords="1,100,20,10,10">[1]</ref>.</s></p>
      <p><s coords="1,1,40,200,10">A range
        <ref type="bibr" target="#b2 #b3 #b4" coords="1,100,40,30,10">[3-5]</ref>
        expanded by GROBID.</s></p>
      <p><s coords="2,1,40,200,10">An unexpanded
        <ref type="bibr" target="#b2" coords="2,100,40,20,10">[3{EN_DASH}5]</ref> range.</s></p>
      <p><s coords="2,1,60,200,10">A targetless numeric
        <ref type="bibr">[7-8]</ref> range.</s></p>
      <p><s coords="2,1,80,200,10">An unlinked
        <ref type="bibr">(Smith et al., 2020)</ref> author-year ref.</s></p>
      <p><s coords="2,1,90,200,10">An unknown target
        <ref type="bibr" target="#b99" coords="2,100,90,10,10">[99]</ref>.</s></p>
      <p><s>No coords here <ref type="bibr" target="#b1">[2]</ref>.</s></p>
    </div>
    <div>
      <head coords="3,1,1,50,10">2.1 Materials and Methods</head>
      <p><s coords="3,1,20,200,10">We measured
        <ref type="bibr" target="#b5">et al.</ref> carefully.</s></p>
      <div>
        <head n="2.1.1" coords="3,1,40,50,10">Setup</head>
        <p><s coords="3,1,60,200,10">Nested subsection text.</s></p>
      </div>
    </div>
    <div>
      <p><s coords="4,1,20,200,10">A headless div
        <ref type="bibr" target="#b1" coords="4,100,20,10,10">[2]</ref>.</s></p>
    </div>
  </body>
  <back><div><listBibl>
    <biblStruct xml:id="b0"><analytic>
      <title level="a" type="main">First ref</title>
      <author><persName>
        <forename type="first">Ada</forename><surname>Lovelace</surname>
      </persName></author>
      <idno type="DOI">https://doi.org/10.1234/Widget.5</idno>
      <idno type="arXiv">arXiv:1810.04805v2[cs.CL]</idno>
    </analytic><monogr>
      <title level="m">Journal of Widgets</title>
      <imprint><date type="published" when="2020-01-02">2020</date></imprint>
    </monogr></biblStruct>
    <biblStruct xml:id="b1"><analytic>
      <title level="a" type="main">Second ref</title></analytic>
      <monogr><imprint><date>2019</date></imprint></monogr></biblStruct>
    <biblStruct xml:id="b2"><monogr><title level="m">Book of Widgets</title>
      <idno>CoRR, abs/1606.08415</idno></monogr></biblStruct>
    <biblStruct xml:id="b3"><analytic>
      <title level="a" type="main">Third</title></analytic></biblStruct>
    <biblStruct xml:id="b4"><analytic>
      <title level="a" type="main">Fourth</title></analytic></biblStruct>
    <biblStruct xml:id="b5"><analytic>
      <title level="a" type="main">Fifth</title>
      <idno type="PMID">32142651</idno></analytic></biblStruct>
    <biblStruct xml:id="b6"><analytic>
      <title level="a" type="main">Sixth</title></analytic></biblStruct>
    <biblStruct><analytic>
      <title level="a" type="main">Seventh, no xml:id</title></analytic></biblStruct>
  </listBibl></div></back>
  </text>
</TEI>
"""


def test_snippet_sections() -> None:
    doc = parse_tei(SNIPPET)
    assert doc.title == "Widget Study"
    assert doc.grobid_version == "0.9.1"
    kinds = [(s.ordinal, s.kind, s.heading, s.number, s.page_from, s.page_to) for s in doc.sections]
    assert kinds[0][1] == SectionKind.ABSTRACT and kinds[0][2] is None
    intro = doc.sections[1]
    assert (
        intro.kind == SectionKind.INTRO and intro.heading == "Introduction" and intro.number == "1"
    )
    assert (intro.page_from, intro.page_to) == (1, 2)
    methods = doc.sections[2]
    # Number in the heading text (no n attribute) is picked up.
    assert methods.kind == SectionKind.METHODS
    assert methods.heading == "2.1 Materials and Methods"
    assert methods.number == "2.1"
    nested = doc.sections[3]
    assert nested.heading == "Setup" and nested.number == "2.1.1"
    # The parent's text does not contain the nested subsection's sentences.
    assert "carefully" in methods.text and "Nested subsection text." not in methods.text
    assert "Nested subsection text." in nested.text
    headless = doc.sections[4]
    assert headless.heading is None and headless.kind == SectionKind.OTHER
    assert headless.page_from == 4


def test_snippet_references() -> None:
    doc = parse_tei(SNIPPET)
    assert len(doc.references) == 8
    by_key = {r.key: r for r in doc.references}
    assert by_key["b0"].title == "First ref"
    assert by_key["b0"].authors == ["Ada Lovelace"]
    assert by_key["b0"].year == 2020
    assert by_key["b0"].venue == "Journal of Widgets"
    assert by_key["b0"].doi == "10.1234/widget.5"  # resolver prefix stripped, lowercased
    assert by_key["b0"].arxiv_id == "1810.04805"  # arXiv:/version/category stripped
    assert by_key["b1"].year == 2019  # from the date text when no @when
    assert by_key["b2"].title == "Book of Widgets"  # monogr-only entry: title is the book
    assert by_key["b2"].arxiv_id == "1606.08415"  # CoRR idno without type
    assert by_key["b5"].pmid == "32142651"
    assert by_key["b7"].key == "b7"  # synthesized xml:id
    assert by_key["b7"].title == "Seventh, no xml:id"


def test_snippet_mentions_and_range_expansion() -> None:
    doc = parse_tei(SNIPPET)
    intro_ordinal = next(s.ordinal for s in doc.sections if s.heading == "Introduction")

    simple = next(m for m in doc.mentions if "[1]" in m.sentence and m.reference_key == "b0")
    assert simple.section_ordinal == intro_ordinal
    assert simple.section_kind == SectionKind.INTRO
    assert simple.page == 1  # from the ref's own coords

    # target="#b2 #b3 #b4" with text "[3-5]": one mention per target key.
    expanded = [m for m in doc.mentions if "expanded by GROBID" in m.sentence]
    assert sorted(m.reference_key for m in expanded) == ["b2", "b3", "b4"]
    assert all(m.page == 1 for m in expanded)

    # Unexpanded en-dash range anchored at #b2: 1-based numeric convention -> b2, b3, b4.
    unexpanded = [m for m in doc.mentions if "unexpanded" in m.sentence]
    assert sorted(m.reference_key for m in unexpanded) == ["b2", "b3", "b4"]
    assert all(m.page == 2 for m in unexpanded)

    # Targetless "[7-8]": numeric convention, "[7]" is b6.
    targetless = [m for m in doc.mentions if "targetless" in m.sentence]
    assert sorted(m.reference_key for m in targetless) == ["b6", "b7"]

    # Author-year ref without target and unknown target "#b99": no mention.
    assert not any("unlinked" in m.sentence for m in doc.mentions)
    assert not any("unknown target" in m.sentence for m in doc.mentions)
    assert not any(m.reference_key == "b99" for m in doc.mentions)

    # Ref without coords: page falls back to the sentence's coords; sentence without coords
    # either: page is None.
    no_coords = next(m for m in doc.mentions if "No coords here" in m.sentence)
    assert no_coords.reference_key == "b1" and no_coords.page is None

    # Abstract citation: section is the abstract (ordinal 0).
    abstract_mention = next(m for m in doc.mentions if "We study widgets" in m.sentence)
    assert abstract_mention.reference_key == "b0"
    assert abstract_mention.section_ordinal == 0
    assert abstract_mention.section_kind == SectionKind.ABSTRACT
    assert abstract_mention.page == 1

    # Headless div mention: its own OTHER section.
    headless_section = next(s for s in doc.sections if s.heading is None and "headless" in s.text)
    headless = next(m for m in doc.mentions if "headless div" in m.sentence)
    assert headless.section_ordinal == headless_section.ordinal
    assert headless.section_kind == SectionKind.OTHER
    assert headless.page == 4


def test_snippet_no_namespace() -> None:
    tei = SNIPPET.replace(' xmlns="http://www.tei-c.org/ns/1.0"', "")
    doc = parse_tei(tei)
    assert doc.title == "Widget Study"
    assert len(doc.references) == 8
    assert doc.mentions


def test_invalid_xml_raises_value_error() -> None:
    with pytest.raises(ValueError, match="invalid TEI XML"):
        parse_tei("<TEI><text><body><div>oops")


# --- coords and expand_targets units ----------------------------------------------


def test_coords_pages() -> None:
    assert coords_pages("1,89.01,246.89,184.25,8.64;2,72.00,491.50,89.09,10.75") == [1, 2]
    assert coords_pages("") == []
    assert coords_pages(None) == []
    assert first_page("3,1,2,3,4;3,5,6,7,8") == 3
    assert first_page(None) is None


@pytest.mark.parametrize(
    ("target", "text", "expected"),
    [
        ("#b3 #b4 #b5", "[3-5]", ["b3", "b4", "b5"]),  # GROBID-expanded range
        ("#b2", "[3-5]", ["b2", "b3", "b4"]),  # unexpanded, 1-based anchor
        ("#b2", f"[3{EN_DASH}5]", ["b2", "b3", "b4"]),  # en dash
        ("#b2", f"[3{EM_DASH}5]", ["b2", "b3", "b4"]),  # em dash
        ("#b2", "[3, 4, 5]", ["b2", "b3", "b4"]),  # list form
        ("#b3", "[3-5]", ["b3", "b4", "b5"]),  # 0-based anchor (b3 == displayed 3)
        (None, "[7-8]", ["b6", "b7"]),  # targetless numeric range: "[7]" is b6
        ("#b0", "[1]", ["b0"]),  # single number: no expansion
        ("#b0", "(Widget, 2020)", ["b0"]),  # author-year text: no numbers
        (None, "(Smith et al., 2020)", []),  # unlinked author-year
        ("#b99", "[99]", []),  # unknown key dropped
        ("#b1", "[1]", ["b1"]),
    ],
)
def test_expand_targets(target: str | None, text: str, expected: list[str]) -> None:
    known = {f"b{i}" for i in range(10)}
    assert expand_targets(target, text, known) == expected


def test_expand_targets_caps_pathological_ranges() -> None:
    # "[1-999]" would expand past the cap: only the endpoints survive, no explosion.
    assert expand_targets("#b0", "[1-999]", {f"b{i}" for i in range(1000)}) == ["b0", "b998"]


def test_url_refs_use_their_target_not_the_line_broken_text() -> None:
    # GROBID keeps the PDF's line break inside the link text ("https://github.com/  google-
    # research/bert"); the section text must carry the clean URL from the ref's target so the
    # regex artifact pass can find the paper's own repository.
    doc = parse_tei(BERT_TEI)
    text = " ".join(section.text for section in doc.sections)
    assert "https://github.com/google-research/bert" in text
    assert "https://github.com/ google-research/bert" not in text
    assert "https://github.com/tensorflow/tensor2tensor" in text  # plain footnote text unchanged


# --- biblScope: volume and pages (R3) -------------------------------------------------------

#: A PNAS-style reference list: no article titles (empty analytic titles), only authors, year,
#: journal, volume and pages — the volume as the biblScope text, the pages as from/to attributes
#: or as a dash-separated text.
PNAS_STYLE_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt>
  <title type="main">Citing paper</title></titleStmt></fileDesc></teiHeader>
<text><body><div><head>1 Intro</head>
<p><s>We cite them <ref type="bibr" target="#b0">[1]</ref>.</s></p></div></body>
<back><listBibl>
<biblStruct xml:id="b0">
  <analytic><title level="a" type="main"></title>
    <author><persName><forename type="first">D. H.</forename>
      <surname>Hubel</surname></persName></author>
    <author><persName><forename type="first">T. N.</forename>
      <surname>Wiesel</surname></persName></author>
  </analytic>
  <monogr><title level="j">J. Physiol. (London)</title>
    <imprint><date type="published" when="1962">1962</date>
      <biblScope unit="volume">160</biblScope>
      <biblScope unit="page" from="106" to="154">106-154</biblScope>
    </imprint>
  </monogr>
</biblStruct>
<biblStruct xml:id="b1">
  <analytic><title level="a" type="main"></title>
    <author><persName><forename type="first">K A C</forename>
      <surname>Martin</surname></persName></author>
  </analytic>
  <monogr><title level="j">Q. J. Exp. Physiol.</title>
    <imprint><date type="published" when="1988">1988</date>
      <biblScope unit="volume">73</biblScope>
      <biblScope unit="page">637\u2013702</biblScope>
    </imprint>
  </monogr>
</biblStruct>
<biblStruct xml:id="b2">
  <analytic><title level="a" type="main"></title>
    <author><persName><surname>Doe</surname></persName></author>
  </analytic>
  <monogr><title level="j">J. Widgets</title>
    <imprint><date type="published" when="2020">2020</date>
      <biblScope unit="volume">e1001</biblScope>
      <biblScope unit="page">S12</biblScope>
    </imprint>
  </monogr>
</biblStruct>
<biblStruct xml:id="b3">
  <analytic><title level="a" type="main">A titled reference with scopes</title>
    <author><persName><forename>Jane</forename>
      <surname>Roe</surname></persName></author>
  </analytic>
  <monogr><title level="j">Nature</title>
    <imprint><date type="published" when="2021">2021</date>
      <biblScope unit="volume">585</biblScope>
      <biblScope unit="pages" from="7600" to="7603">7600-7603</biblScope>
    </imprint>
  </monogr>
</biblStruct>
</listBibl></back>
</text></TEI>"""


def test_pnas_style_bibl_scopes_volume_and_pages() -> None:
    doc = parse_tei(PNAS_STYLE_TEI)
    by_key = {r.key: r for r in doc.references}
    assert len(by_key) == 4
    # b0: empty analytic title stays empty (normalized to None downstream), venue from the
    # monogr; volume from the scope text, pages from the from/to attributes
    b0 = by_key["b0"]
    assert not b0.title and b0.venue == "J. Physiol. (London)"
    assert b0.authors == ["D. H. Hubel", "T. N. Wiesel"] and b0.year == 1962
    assert b0.volume == "160" and b0.first_page == "106" and b0.last_page == "154"
    # b1: the page range given only as text, split on the en dash
    b1 = by_key["b1"]
    assert b1.volume == "73" and b1.first_page == "637" and b1.last_page == "702"
    assert b1.venue == "Q. J. Exp. Physiol." and b1.year == 1988
    # b2: non-numeric scope values are kept as text
    b2 = by_key["b2"]
    assert b2.volume == "e1001" and b2.first_page == "S12" and b2.last_page == "S12"
    # b3: a titled reference also carries its scopes; unit="pages" works too
    b3 = by_key["b3"]
    assert b3.title == "A titled reference with scopes"
    assert b3.volume == "585" and b3.first_page == "7600" and b3.last_page == "7603"
