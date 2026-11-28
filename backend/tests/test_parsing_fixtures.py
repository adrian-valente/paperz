"""Fixture-driven tests for ``paperz.parsing.tei.parse_tei`` against all recorded GROBID 0.9.1-crf
outputs in ``tests/fixtures/grobid/`` (listed in ``tests/fixtures/grobid.manifest.json``).

Every fixture gets the structural invariants (reference count equals the number of
``<biblStruct>`` in the bibliography, no mention points at an unknown reference, mention coverage
above a floor, DOIs/arXiv ids extracted, pages and abstract sane); each paper additionally gets
style-specific expectations (section kinds, fragment heads folded, numeric vs author-year
citations). No live GROBID anywhere — these are recorded files.
"""

import json
from pathlib import Path

import pytest
from lxml import etree

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import ParsedDocument
from paperz.parsing.sections import is_fragment_head
from paperz.parsing.tei import parse_tei

FIXTURES_DIR = Path(__file__).parent / "fixtures"
GROBID_DIR = FIXTURES_DIR / "grobid"
MANIFEST = json.loads((FIXTURES_DIR / "grobid.manifest.json").read_text())
TEI_NS = {"t": "http://www.tei-c.org/ns/1.0"}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"

FIXTURES = sorted(MANIFEST["fixtures"])


def load(name: str) -> tuple[ParsedDocument, etree._Element]:
    """The parsed document and the raw XML root of one fixture."""
    entry = MANIFEST["fixtures"][name]
    path = GROBID_DIR / entry["file"]
    assert path.exists(), f"manifest entry {name} points at missing {path}"
    tei = path.read_text()
    return parse_tei(tei), etree.fromstring(tei.encode("utf-8"))


@pytest.mark.parametrize("name", FIXTURES)
def test_fixture_invariants(name: str) -> None:
    doc, root = load(name)

    assert doc.grobid_version == "0.9.1"
    assert doc.title and len(doc.title) > 10

    # The abstract is section 0 and matches the ParsedDocument.abstract field.
    abstract = doc.sections[0]
    assert abstract.kind == SectionKind.ABSTRACT and abstract.ordinal == 0
    assert doc.abstract == abstract.text and 200 < len(abstract.text) < 3000

    # One parsed reference per <biblStruct>, keys are exactly the xml:ids.
    bibl = root.findall(".//t:listBibl/t:biblStruct", TEI_NS)
    assert len(doc.references) == len(bibl) > 0
    xml_ids = {b.get(XML_ID) for b in bibl}
    assert {r.key for r in doc.references} == xml_ids
    assert len({r.key for r in doc.references}) == len(doc.references)

    # DOIs/arXiv ids extracted where present in the bibliography.
    doi_idnos = root.findall('.//t:listBibl//t:idno[@type="DOI"]', TEI_NS)
    assert sum(1 for r in doc.references if r.doi) == len(doi_idnos)
    arxiv_idnos = root.findall('.//t:listBibl//t:idno[@type="arXiv"]', TEI_NS) + root.findall(
        './/t:listBibl//t:idno[@type="arxiv"]', TEI_NS
    )
    assert sum(1 for r in doc.references if r.arxiv_id) >= len(arxiv_idnos)
    for ref in doc.references:
        if ref.doi:
            assert ref.doi == ref.doi.lower() and not ref.doi.startswith(("http", "doi:"))

    # Mentions: only known reference keys, every one with a sentence and a valid section.
    keys = {r.key for r in doc.references}
    assert doc.mentions
    for mention in doc.mentions:
        assert mention.reference_key in keys
        assert mention.sentence.strip()
        assert mention.section_ordinal is None or 0 <= mention.section_ordinal < len(doc.sections)
        if mention.section_ordinal is not None:
            assert doc.sections[mention.section_ordinal].kind == mention.section_kind

    # Coverage: the fraction of references cited at least once (GROBID fails to link some
    # author-year refs; the floor is what the recorded fixtures actually achieve).
    mentioned = {m.reference_key for m in doc.mentions}
    assert len(mentioned & keys) / len(keys) >= 0.70

    # Sections: sequential ordinals, page ranges sane, pages within the document.
    assert [s.ordinal for s in doc.sections] == list(range(len(doc.sections)))
    pages = [p for s in doc.sections for p in (s.page_from, s.page_to) if p is not None]
    assert pages and min(pages) >= 1
    for s in doc.sections:
        if s.page_from is not None and s.page_to is not None:
            assert s.page_from <= s.page_to
    for m in doc.mentions:
        if m.page is not None:
            assert min(pages) <= m.page <= max(pages)


@pytest.mark.parametrize("name", FIXTURES)
def test_fixture_no_fragment_or_caption_heads(name: str) -> None:
    """Sentence-fragment and figure/table-caption heads are folded into the previous section
    (except a fragment that appears before any real body section, which is kept). Headless divs
    are kept as ``other`` sections — they carry text."""
    doc, _ = load(name)
    body_sections = doc.sections[1:]  # after the abstract
    assert body_sections
    for section in body_sections[1:]:
        if section.heading is not None:
            assert not is_fragment_head(section.heading, section.number), section.heading


def test_attention_numeric_style() -> None:
    doc, _ = load("arxiv_1706_03762_attention")
    assert doc.title == "Attention Is All You Need"
    kinds = {s.heading: s.kind for s in doc.sections if s.heading}
    assert kinds["Introduction"] == SectionKind.INTRO
    assert kinds["Background"] == SectionKind.INTRO
    assert kinds["Model Architecture"] == SectionKind.METHODS
    assert kinds["Training"] == SectionKind.METHODS
    assert kinds["Results"] == SectionKind.RESULTS
    assert kinds["Conclusion"] == SectionKind.CONCLUSION
    assert len(doc.references) == 40
    # Numeric style: GROBID expands ranges itself, every ref carries a single target.
    assert all(" " not in (m.reference_key or "") for m in doc.mentions)


def test_bert_author_year() -> None:
    doc, _ = load("bert_arxiv_1810.04805")
    kinds = {s.heading: s.kind for s in doc.sections if s.heading}
    assert kinds["Related Work"] == SectionKind.INTRO
    assert kinds["Experiments"] == SectionKind.RESULTS
    assert kinds["Pre-training BERT"] == SectionKind.METHODS
    assert len(doc.references) == 55
    assert sum(1 for r in doc.references if r.doi) == 1


def test_biorxiv_preprint() -> None:
    doc, _ = load("biorxiv_2020_notch_tlr_monocytes")
    heads = {s.heading: s for s in doc.sections if s.heading}
    assert heads["Data availability"].kind == SectionKind.DATA_AVAILABILITY
    assert heads["Materials and methods"].kind == SectionKind.METHODS
    assert heads["Statistical analysis"].kind == SectionKind.METHODS
    assert heads["Introduction"].kind == SectionKind.INTRO
    assert len(doc.references) == 59
    # 43 of the 59 references carry a DOI.
    assert sum(1 for r in doc.references if r.doi) == 43
    # Author-year style: some refs could not be linked by GROBID (no target) -> no mention.
    assert len({m.reference_key for m in doc.mentions}) / len(doc.references) >= 0.70


def test_cell_star_methods() -> None:
    doc, _ = load("cell_2019_ms4a3_fate_mapping")
    heads = {s.heading: s.kind for s in doc.sections if s.heading}
    assert heads["INTRODUCTION"] == SectionKind.INTRO
    assert heads["RESULTS"] == SectionKind.RESULTS
    assert heads["DISCUSSION"] == SectionKind.DISCUSSION
    assert heads["METHODS"] == SectionKind.METHODS
    # STAR Methods subsection heads land in methods.
    method_details = next(
        s for s in doc.sections if s.heading and s.heading.startswith("METHOD DETAILS")
    )
    assert method_details.kind == SectionKind.METHODS
    assert sum(1 for s in doc.sections if s.kind == SectionKind.METHODS) >= 4
    # The sentence fragment "for gating strategy)." was folded, not turned into a section.
    assert "for gating strategy)." not in heads
    assert not any(h and h.lower().startswith("figure") for h in heads)
    assert len(doc.references) == 48
    assert len({m.reference_key for m in doc.mentions}) / len(doc.references) >= 0.95


def test_cureus_case_report() -> None:
    doc, _ = load("cureus_2020_case_report")
    heads = {s.heading: s.kind for s in doc.sections if s.heading}
    assert heads["Introduction"] == SectionKind.INTRO
    assert heads["Case Presentation"] == SectionKind.OTHER  # no dedicated kind
    assert heads["Discussion"] == SectionKind.DISCUSSION
    assert heads["Conclusions"] == SectionKind.CONCLUSION
    # Every reference is cited at least once, and the FIGURE heads were folded away.
    assert {m.reference_key for m in doc.mentions} == {r.key for r in doc.references}
    assert not any(h and h.upper().startswith("FIGURE") for h in heads)
    assert sum(1 for r in doc.references if r.doi) == 10


def test_ncomms_numeric_with_data_availability() -> None:
    doc, _ = load("ncomms_2016_monocyte_notch")
    heads = {s.heading: s.kind for s in doc.sections if s.heading}
    assert heads["Data availability."] == SectionKind.DATA_AVAILABILITY
    assert heads["Methods"] == SectionKind.METHODS
    assert heads["Statistical analysis."] == SectionKind.METHODS
    assert heads["Results"] == SectionKind.RESULTS
    assert heads["Discussion"] == SectionKind.DISCUSSION
    assert len(doc.references) == 51
    # Numeric citations: single-target refs whose text is a bare number like "12" or "[5]".
    numeric = [m for m in doc.mentions if any(ch.isdigit() for ch in m.sentence)]
    assert len(numeric) >= 50
    assert len({m.reference_key for m in doc.mentions}) / len(doc.references) >= 0.90


def test_plosone_materials_and_methods() -> None:
    doc, _ = load("plosone_2012_tmprss2_hat")
    heads = {s.heading: s.kind for s in doc.sections if s.heading}
    assert heads["Materials and Methods"] == SectionKind.METHODS
    assert heads["Results"] == SectionKind.RESULTS
    assert heads["Introduction"] == SectionKind.INTRO
    assert len(doc.references) == 54
    assert {m.reference_key for m in doc.mentions} == {r.key for r in doc.references}
