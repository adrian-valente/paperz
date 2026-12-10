"""Tests for GROBID table fragments are not stored as references.

GROBID sometimes turns a table row into a ``biblStruct`` (no title, no authors, no year, no ids,
mostly numbers and short tokens, e.g. "0.82 0.79 91.2"). :func:`paperz.parsing.tei.parse_tei`
drops them (:func:`~paperz.parsing.tei._is_table_fragment`,
:func:`~paperz.parsing.tei.looks_like_table_row`).

Two directions are tested:

- **no real reference is dropped**: every recorded TEI fixture under
 ``tests/fixtures/grobid/`` is parsed, and every ``biblStruct`` in the raw XML that carries an
 identity — a title, an author, a year, an idno, or an http(s) URL — must still be present in the
 parsed document with its title/authors/year intact;
- **synthetic table fragments built from real shapes are dropped**, and mentions pointing at them
 disappear, while the real references around them are kept.
"""

import re
from pathlib import Path

import pytest
from lxml import etree

from paperz.parsing.tei import looks_like_table_row, parse_tei
from tests.fixture_support import PRIVATE_FIXTURES_DIR

pytestmark = pytest.mark.db

GROBID_DIR = Path(__file__).parent / "fixtures" / "grobid"
PRIVATE_GROBID_DIR = PRIVATE_FIXTURES_DIR / "grobid"
# The public corpus plus, in the private repository, the recordings that cannot be redistributed
# (marked ``private_fixtures`` and skipped in the public export).
FIXTURE_FILES = [pytest.param(p, id=p.name) for p in sorted(GROBID_DIR.glob("*.tei.xml"))]
if PRIVATE_GROBID_DIR.is_dir():
    FIXTURE_FILES += [
        pytest.param(p, id=f"{p.name} [private]", marks=pytest.mark.private_fixtures)
        for p in sorted(PRIVATE_GROBID_DIR.glob("*.tei.xml"))
    ]

XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")


# --- unit: the table-row heuristic -------------------------------------------------------------

TABLE_ROWS = [
    "0.82 0.79 91.2",
    "1 2.31 0.05 <0.001 ns",
    "3 4 5",
    "0.5 ± 0.1 12%",
    "p < 0.001",
]

NOT_TABLE_ROWS = [
    "Nature 546:123",  # a real word
    "Cambridge University Press",
    "arXiv:1706.03762",
    "vs",  # too short
    "0.82 0.79",  # fewer than 3 tokens
    "J. Smith",
    "See Table 2 for details",  # real words
]


@pytest.mark.parametrize("text", TABLE_ROWS)
def test_table_rows_look_like_table_rows(text: str) -> None:
    assert looks_like_table_row(text), text


@pytest.mark.parametrize("text", NOT_TABLE_ROWS)
def test_reference_text_does_not_look_like_a_table_row(text: str) -> None:
    assert not looks_like_table_row(text), text


# --- corpus: no real reference of any fixture is dropped ---------------------------------------


def _el_text(el: etree._Element) -> str:
    """Whitespace-collapsed text of an element (lxml's itertext is typed str | bytes)."""
    parts = [part for part in el.itertext() if isinstance(part, str)]
    return " ".join("".join(parts).split())


def _bibl_identity(bibl: etree._Element) -> bool:
    """Whether a raw ``biblStruct`` carries a reference identity (title / author / year / id /
    URL) — the corpus guarantee: such references are never dropped."""
    for title in bibl.iter("title"):
        text = _el_text(title)
        if text and not looks_like_table_row(text):
            return True
    for tag in ("author", "editor"):
        for holder in bibl.iter(tag):
            if holder.find("persName") is not None:
                return True
    for date in bibl.iter("date"):
        if _YEAR_RE.search(date.get("when") or (date.text or "")):
            return True
    for idno in bibl.iter("idno"):
        if (idno.text or "").strip():
            return True
    for ptr in bibl.iter("ptr"):
        if (ptr.get("target") or "").startswith(("http://", "https://")):
            return True
    return False


@pytest.mark.parametrize("path", FIXTURE_FILES)
def test_fixture_corpus_keeps_every_reference_with_an_identity(path: Path) -> None:
    tei = path.read_text()
    doc = parse_tei(tei)
    root = etree.fromstring(tei.encode())
    for element in root.iter():
        if isinstance(element.tag, str):
            element.tag = etree.QName(element).localname
    identity_keys: list[str] = []
    index = 0
    for list_bibl in root.iter("listBibl"):
        for bibl in list_bibl.iter("biblStruct"):
            key = bibl.get(XML_ID) or f"b{index}"
            index += 1
            if _bibl_identity(bibl):
                identity_keys.append(key)
    assert identity_keys, f"{path.name}: the fixture corpus must carry identified references"
    parsed_by_key = {ref.key: ref for ref in doc.references}
    for key in identity_keys:
        assert key in parsed_by_key, f"{path.name}: reference {key} was dropped"
        ref = parsed_by_key[key]
        assert (
            ref.title
            or ref.authors
            or ref.year is not None
            or ref.doi
            or ref.arxiv_id
            or ref.pmid
            or ref.url
            or ref.venue  # a monogr-only entry (e.g. a product sheet) keeps its journal title
        ), f"{path.name}: reference {key} lost its identity"


@pytest.mark.parametrize("path", FIXTURE_FILES)
def test_fixture_corpus_keeps_all_references_that_are_not_table_rows(path: Path) -> None:
    """Stronger corpus check: the only references parse_tei may drop are table fragments — every
    biblStruct that is not a table row (by the same identity rule) must survive."""
    tei = path.read_text()
    doc = parse_tei(tei)
    root = etree.fromstring(tei.encode())
    for element in root.iter():
        if isinstance(element.tag, str):
            element.tag = etree.QName(element).localname
    kept = 0
    index = 0
    for list_bibl in root.iter("listBibl"):
        for bibl in list_bibl.iter("biblStruct"):
            key = bibl.get(XML_ID) or f"b{index}"
            index += 1
            text = _el_text(bibl)
            has_identity = _bibl_identity(bibl)
            is_row = looks_like_table_row(text) and not has_identity
            if not is_row:
                kept += 1
                assert key in {ref.key for ref in doc.references}, (
                    f"{path.name}: non-table-row reference {key} was dropped"
                )
    assert kept >= len(doc.references)  # sanity: the corpus has real references


# --- synthetic fragments built from real shapes -------------------------------------------------

SYNTHETIC_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Paper with a table</title></titleStmt></fileDesc>
<profileDesc><abstract><p><s>We report numbers.</s></p></abstract></profileDesc></teiHeader>
<text><body>
<div><head>2 Results</head>
<p><s>Our method scores well <ref type="bibr" target="#b0">[1]</ref> unlike
<ref type="bibr" target="#b2">[3]</ref>.</s></p>
<table><row><cell>0.82</cell><cell>0.79</cell><cell>91.2</cell></row></table>
</div>
</body>
<back><listBibl>
<biblStruct xml:id="b0" status="extracted">
  <analytic><title level="a">Attention is all you need</title>
    <author><persName><forename>Ashish</forename><surname>Vaswani</surname></persName></author>
  </analytic>
  <monogr><title level="j">Advances in Neural Information Processing Systems</title>
    <imprint><date when="2017">2017</date></imprint></monogr>
</biblStruct>
<biblStruct xml:id="b1" status="extracted">
  <monogr><title level="m" type="main">A monograph with only a title</title>
    <imprint><publisher>Some Publisher</publisher><date when="2001">2001</date></imprint></monogr>
</biblStruct>
<biblStruct xml:id="b2" status="extracted">
  <monogr><title level="m" type="main">0.82 0.79 91.2</title>
    <imprint><biblScope unit="page">3</biblScope></imprint></monogr>
</biblStruct>
<biblStruct xml:id="b3">
  <note type="raw">1 2.31 0.05 &lt;0.001 ns</note>
</biblStruct>
</listBibl></back>
</text></TEI>"""


def test_synthetic_table_fragments_are_dropped_and_real_references_kept() -> None:
    doc = parse_tei(SYNTHETIC_TEI)
    keys = [ref.key for ref in doc.references]
    assert keys == ["b0", "b1"]  # b2/b3 (table rows) are gone
    by_key = {ref.key: ref for ref in doc.references}
    assert by_key["b0"].title == "Attention is all you need"
    assert by_key["b0"].authors == ["Ashish Vaswani"]
    assert by_key["b0"].year == 2017
    assert by_key["b1"].title == "A monograph with only a title"
    assert by_key["b1"].year == 2001
    # the mention targeting the dropped fragment b2 is gone; the one to b0 stays
    cited_keys = {mention.reference_key for mention in doc.mentions}
    assert cited_keys == {"b0"}


def test_synthesized_keys_stay_stable_when_a_fragment_is_dropped() -> None:
    """A biblStruct without ``xml:id`` after a dropped fragment keeps its ``b<index>`` key (the
    index counts every biblStruct, dropped ones included)."""
    tei = SYNTHETIC_TEI.replace(
        '<biblStruct xml:id="b1" status="extracted">',
        '<biblStruct status="extracted">',  # no xml:id: key synthesized as b1
    )
    doc = parse_tei(tei)
    keys = [ref.key for ref in doc.references]
    assert keys == ["b0", "b1"]


def test_reference_with_year_or_id_is_never_a_fragment() -> None:
    tei = SYNTHETIC_TEI.replace(
        '<biblStruct xml:id="b3">\n'
        '  <note type="raw">1 2.31 0.05 &lt;0.001 ns</note>\n</biblStruct>',
        '<biblStruct xml:id="b3">\n  <monogr><title level="m">0.82 0.79 91.2</title>'
        "<imprint>"
        '<date when="2019">2019</date></imprint></monogr>\n</biblStruct>',
    )
    doc = parse_tei(tei)
    assert "b3" in {ref.key for ref in doc.references}  # has a year: kept
    by_key = {ref.key: ref for ref in doc.references}
    assert by_key["b3"].year == 2019
