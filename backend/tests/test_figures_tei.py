"""Tests for the figures and tables of ``paperz.parsing.tei.parse_tei`` (sprint 7, lane F1).

``ParsedDocument.figures`` holds one :class:`ParsedFigure` per kept ``<figure>`` in document
order: the label from ``<label>`` else the label written in the ``<head>`` after
Figure/Fig./Table/Supplementary ("Table S1" -> "S1"), the caption the ``figDesc`` sentences
joined with a space (kept as is when it repeats the head), the page of the caption sentences'
coords, and the bbox — the union of the caption boxes **on that page** (a figure has no coords
of its own, and the head's coords are not the caption's). Noise is skipped: a figure with
neither a label nor a caption, one whose only content is a bare-digit head, and duplicates
(same caption and page as a kept figure — the labelled one wins). A figure with a label but no
caption is kept.

The exact cases come from a small synthetic TEI (whose ``<s>`` elements sit directly next to
each other, so a glued join would show); the recorded shapes come from the seven public GROBID
fixtures in ``tests/fixtures/grobid/`` (all contain figures and tables). The existing
sections/references/mentions output is unchanged (``test_parsing_tei.py`` stays green untouched).
"""

import pytest

from paperz.contracts.parsing import ParsedFigureBBox
from paperz.parsing.tei import _head_label, coords_boxes, parse_tei
from tests.grobid_fixture_support import grobid_params, load_tei, public_fixture_names

BERT = "acl_n19_1423_bert"

#: A small synthetic TEI with the edge cases. Note the ``<s>`` elements of a caption sit
#: directly next to each other (no whitespace between them — GROBID writes them glued), so the
#: parser must join them with a space itself. ``fig_0``'s head carries coords (teiCoordinates
#: includes ``head``): they must NOT contribute to the bbox. The duplicate ``fig_dup_first``
#: (same caption and page as ``fig_0``, no label) comes first: the labelled ``fig_0`` replaces
#: it in place. ``fig_dup`` is a later unlabelled duplicate of ``fig_0``: skipped.
SYNTHETIC_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Figure test</title></titleStmt></fileDesc>
<profileDesc><abstract><p>
  <s coords="1,10,20,100,10">An abstract sentence.</s>
  </p></abstract></profileDesc>
</teiHeader>
<text><body>
<div><head>1 Intro</head><p><s coords="1,72,100,200,9">Intro text.</s></p></div>
<figure xml:id="fig_dup_first"><head>(</head><figDesc><div><p>
  <s coords="2,10,10,10,10">Part one. Part two.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_0"><head coords="2,999,999,5,5">Figure 1 :</head><label>1</label>
<figDesc><div><p>
<s coords="2,72,260,273,8">Part one.</s><s coords="2,347,260,177,8;2,72,272,203,8">Part two.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_noise"><head>[</head></figure>
<figure xml:id="fig_bare_digit"><head>2</head></figure>
<figure xml:id="fig_label_only"><head>Figure 8</head><label>8</label></figure>
<figure type="table" xml:id="tab_0"><head>Table 2 .</head><label>2</label>
<figDesc><div><p><s coords="3,10,20,100,10">A table caption.</s></p></div></figDesc>
<table><row><cell>x</cell></row></table></figure>
<figure xml:id="fig_head_label"><head>Figure 7 |</head><figDesc><div><p>
  <s coords="4,1,2,3,4">Caption with the label only in the head.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_sup"><head>Supplementary Figure 3</head><figDesc><div><p>
  <s coords="5,5,5,5,5">A supplementary caption.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_tab_s"><head>Table S1</head><figDesc><div><p>
  <s coords="6,6,6,6,6">A prefixed table label.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_a1"><head>Figure A1</head><figDesc><div><p>
  <s coords="7,7,7,7,7">An A-prefixed figure label.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_nocoords"><head>Figure 9</head><label>9</label><figDesc><div><p>
  <s>No coords on this sentence.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_nan"><head>Figure 10</head><label>10</label><figDesc><div><p>
  <s coords="8,nan,10,50,10">A caption with a NaN box.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_multipage"><head>Figure 11</head><label>11</label><figDesc><div><p>
  <s coords="6,10,10,50,10;7,20,30,40,10">Caption spanning two pages.</s>
</p></div></figDesc></figure>
<figure xml:id="fig_p_fallback"><head>Figure 12</head><label>12</label><figDesc>
  <p coords="9,1,2,3,4">Plain paragraph caption (no segmentation).</p>
</figDesc></figure>
<figure xml:id="fig_dup"><head>(</head><figDesc><div><p>
  <s coords="2,10,10,10,10">Part one. Part two.</s>
</p></div></figDesc></figure>
</body></text></TEI>"""


def test_coords_boxes_parses_and_skips_bad_parts() -> None:
    assert coords_boxes(None) == []
    assert coords_boxes("") == []
    assert coords_boxes("3,72.00,260.13,273.15,8.64;4,1,2,3,4") == [
        (3, 72.0, 260.13, 273.15, 8.64),
        (4, 1.0, 2.0, 3.0, 4.0),
    ]
    # not five numeric fields: skipped, not an error
    assert coords_boxes("3,72.00,260.13") == []
    assert coords_boxes("x,72.00,260.13,273.15,8.64") == []
    assert coords_boxes("3,72.00,260.13,273.15,abc;5,1,2,3,4") == [(5, 1.0, 2.0, 3.0, 4.0)]
    # non-finite boxes (nan/inf parse as floats but would break the jsonb write): skipped
    assert coords_boxes("8,nan,10.0,50.0,10.0;9,inf,1,2,3;5,1,2,3,4") == [(5, 1.0, 2.0, 3.0, 4.0)]


@pytest.mark.parametrize(
    ("head", "label"),
    [
        ("Figure 1 :", "1"),
        ("Figure 7 |", "7"),
        ("Table 8 .", "8"),
        ("Table S1", "S1"),
        ("Figure A1", "A1"),
        ("Supplementary Figure 3", "3"),
        ("Fig. S2", "S2"),
        ("2 .", "2"),
        ("3a.", "3a"),
        ("(", None),
        ("[", None),
    ],
)
def test_head_label(head: str, label: str | None) -> None:
    assert _head_label(head) == label


def test_synthetic_tei_figures() -> None:
    doc = parse_tei(SYNTHETIC_TEI)
    figures = doc.figures
    # noise skipped (head "["), the bare-digit head skipped, and the two duplicates of fig_0
    # collapsed into it: 11 kept, ordinals in document order
    assert [f.ordinal for f in figures] == list(range(11))

    first = figures[0]
    assert first.kind == "figure" and first.label == "1"
    # the caption sentences are joined with a space (the <s> elements sit glued in the XML)
    assert first.caption == "Part one. Part two."
    assert first.page == 2
    # the union of the three caption boxes on page 2 — the head's coords (999, 999) are NOT
    # part of it (the bbox is the caption's, not the figure's)
    bbox = first.bbox
    assert bbox is not None
    assert bbox.page == 2
    assert bbox.x == pytest.approx(72.0)
    assert bbox.y == pytest.approx(260.0)
    assert bbox.w == pytest.approx(452.0)
    assert bbox.h == pytest.approx(20.0)

    # a figure with a label but no caption is kept (label "8", no page, no bbox)
    label_only = figures[1]
    assert label_only.label == "8" and label_only.caption is None
    assert label_only.page is None and label_only.bbox is None

    table = figures[2]
    assert table.kind == "table" and table.label == "2"
    assert table.caption == "A table caption."
    assert table.page == 3
    assert table.bbox == ParsedFigureBBox(page=3, x=10.0, y=20.0, w=100.0, h=10.0)

    # label from the head when there is no <label>
    assert figures[3].label == "7" and figures[3].page == 4
    assert figures[3].bbox == ParsedFigureBBox(page=4, x=1.0, y=2.0, w=3.0, h=4.0)
    # prefixed labels are kept whole
    assert figures[4].label == "3" and figures[4].caption == "A supplementary caption."
    assert figures[5].label == "S1" and figures[5].page == 6
    assert figures[6].label == "A1" and figures[6].page == 7

    # caption without coords: page and bbox are None
    no_coords = figures[7]
    assert no_coords.label == "9"
    assert no_coords.caption == "No coords on this sentence."
    assert no_coords.page is None and no_coords.bbox is None

    # a NaN box is skipped: no page, no bbox, the caption is kept
    nan_fig = figures[8]
    assert nan_fig.label == "10" and nan_fig.caption == "A caption with a NaN box."
    assert nan_fig.page is None and nan_fig.bbox is None

    # caption spanning pages: the page is the first one, the bbox only that page's boxes
    multipage = figures[9]
    assert multipage.label == "11" and multipage.page == 6
    assert multipage.bbox == ParsedFigureBBox(page=6, x=10.0, y=10.0, w=50.0, h=10.0)

    # the <p> fallback (segmentation off): caption and box come from the <p>
    p_fallback = figures[10]
    assert p_fallback.label == "12"
    assert p_fallback.caption == "Plain paragraph caption (no segmentation)."
    assert p_fallback.page == 9
    assert p_fallback.bbox == ParsedFigureBBox(page=9, x=1.0, y=2.0, w=3.0, h=4.0)

    # the rest of the document parses as before (the figDesc divs are sections of their own —
    # pre-existing behaviour, unchanged by the figures output)
    assert doc.title == "Figure test"
    assert doc.abstract == "An abstract sentence."
    assert doc.sections[1].heading == "1 Intro"
    assert doc.references == [] and doc.mentions == []


def test_bert_fixture_figures_and_tables() -> None:
    doc = parse_tei(load_tei(BERT))
    figures = doc.figures
    # 9 <figure> elements, one noise (fig_1, head "[") -> 8 kept
    assert [f.ordinal for f in figures] == list(range(8))
    assert [f.kind for f in figures] == ["figure"] * 4 + ["table"] * 4
    assert [f.label for f in figures] == ["1", "2", "3", "4", "1", "2", "4", "8"]
    assert [f.page for f in figures] == [3, 5, 13, 15, 6, 6, 7, 16]
    # the caption keeps the repeated head as is ("Figure1: …" — GROBID writes it without the
    # space), and its sentences are joined with a space
    assert figures[0].caption is not None
    assert figures[0].caption.startswith("Figure1: Overall pre-training and fine-tuning")
    assert "for BERT. Apart from" in figures[0].caption
    assert figures[7].caption == "Ablation over different masking strategies."
    # fig_0's caption box: the union of its five sentences' boxes on page 3
    bbox = figures[0].bbox
    assert bbox is not None
    assert bbox.page == 3
    assert bbox.x == pytest.approx(72.0)
    assert bbox.y == pytest.approx(260.13)
    assert bbox.w == pytest.approx(453.55)
    assert bbox.h == pytest.approx(56.46)
    # every bbox is on the figure's page
    for f in figures:
        assert f.bbox is not None and f.bbox.page == f.page


@pytest.mark.parametrize(
    ("tei_name", "expected"),
    [
        (BERT, 8),  # 9 <figure> elements, 1 noise
        ("ncomms_2016_monocyte_notch", 11),  # 16 elements, 5 duplicates dropped
        ("biorxiv_2020_notch_tlr_monocytes", 18),  # 1 noise; labels S1-S3 recovered
        ("arxiv_2205_09328_transtab", 17),
        ("immunity_2022_resident_memory_b", 9),
        ("plosone_2012_tmprss2_hat", 5),
        ("cureus_2020_case_report", 1),  # 3 elements, 2 noise
    ],
)
def test_fixture_figure_counts(tei_name: str, expected: int) -> None:
    doc = parse_tei(load_tei(tei_name))
    assert len(doc.figures) == expected
    assert [f.ordinal for f in doc.figures] == list(range(expected))


def test_ncomms_duplicate_figures_dropped_keeping_the_labelled_one() -> None:
    doc = parse_tei(load_tei("ncomms_2016_monocyte_notch"))
    captions_pages = [(f.caption, f.page) for f in doc.figures]
    assert len(captions_pages) == len(set(captions_pages)), "no duplicate (caption, page) kept"
    # the duplicates GROBID emits are label-less; every kept duplicate-free figure that had a
    # labelled twin keeps its label
    labelled = [f for f in doc.figures if f.label is not None]
    assert len(labelled) >= 8


def test_biorxiv_supplementary_labels_kept_whole() -> None:
    doc = parse_tei(load_tei("biorxiv_2020_notch_tlr_monocytes"))
    labels = {f.label for f in doc.figures}
    assert {"S1", "S2", "S3"} <= labels


#: The three dedupe traps: same caption+page but different labels ("(continued)" figures),
#: same caption+page but different kinds (figure vs table), and an unlabelled copy + Figure 1 +
#: Figure 9 with the same caption+page (only the unlabelled copy collapses into Figure 1).
DEDUPE_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Dedupe test</title></titleStmt></fileDesc>
</teiHeader>
<text><body>
<div><head>1 Intro</head><p><s coords="1,72,100,200,9">Intro text.</s></p></div>
<figure><head>Figure 3</head><label>3</label><figDesc><div><p>
  <s coords="5,1,1,10,10">Caption (continued).</s>
</p></div></figDesc></figure>
<figure><head>Figure 4</head><label>4</label><figDesc><div><p>
  <s coords="5,2,2,10,10">Caption (continued).</s>
</p></div></figDesc></figure>
<figure><head>Figure 1</head><label>1</label><figDesc><div><p>
  <s coords="6,1,1,10,10">Results.</s>
</p></div></figDesc></figure>
<figure type="table"><head>Table 1</head><label>1</label><figDesc><div><p>
  <s coords="6,2,2,10,10">Results.</s>
</p></div></figDesc></figure>
<figure><head>(</head><figDesc><div><p>
  <s coords="7,1,1,10,10">Same.</s>
</p></div></figDesc></figure>
<figure><head>Figure 1</head><label>1</label><figDesc><div><p>
  <s coords="7,2,2,10,10">Same.</s>
</p></div></figDesc></figure>
<figure><head>Figure 9</head><label>9</label><figDesc><div><p>
  <s coords="7,3,3,10,10">Same.</s>
</p></div></figDesc></figure>
</body></text></TEI>"""


def test_dedupe_key_is_kind_caption_page_and_labels() -> None:
    doc = parse_tei(DEDUPE_TEI)
    figures = doc.figures
    # all six <figure> elements are kept except the unlabelled copy of "Same." (collapsed into
    # Figure 1, the labelled one): 6 kept, in document order
    assert [f.ordinal for f in figures] == list(range(6))
    assert [(f.kind, f.label, f.caption, f.page) for f in figures] == [
        ("figure", "3", "Caption (continued).", 5),  # different label: NOT a duplicate
        ("figure", "4", "Caption (continued).", 5),  # different label: NOT a duplicate
        ("figure", "1", "Results.", 6),
        ("table", "1", "Results.", 6),  # different kind: NOT a duplicate of the figure
        ("figure", "1", "Same.", 7),  # the labelled one replaced the unlabelled copy in place
        ("figure", "9", "Same.", 7),  # label differs from Figure 1's: NOT a duplicate
    ]


@pytest.mark.parametrize("tei_name", grobid_params())
def test_every_fixture_figures_are_well_formed(tei_name: str) -> None:
    """On every recorded fixture (public, and the private ones where they exist): ordinals
    sequential, kinds valid, no duplicate (caption, page), the page within the document, the
    bbox on that page with positive finite size."""
    doc = parse_tei(load_tei(tei_name))
    figures = doc.figures
    assert [f.ordinal for f in figures] == list(range(len(figures)))
    keys = [(f.caption, f.page) for f in figures if f.caption is not None]
    assert len(keys) == len(set(keys)), "duplicates kept"
    for f in figures:
        assert f.kind in ("figure", "table")
        assert f.label is None or isinstance(f.label, str)
        if f.page is not None:
            assert f.page >= 1
        if f.bbox is not None:
            assert f.bbox.page == f.page
            assert f.bbox.w > 0 and f.bbox.h > 0
            assert all(
                v == v and abs(v) != float("inf") for v in (f.bbox.x, f.bbox.y, f.bbox.w, f.bbox.h)
            ), "no NaN/inf in the bbox"
    if tei_name == BERT:
        assert len(figures) == 8
        assert {f.kind for f in figures} == {"figure", "table"}


def test_public_fixtures_all_have_figures() -> None:
    """The seven public fixtures contain figures and tables (the premise of this test file)."""
    names = public_fixture_names()
    assert len(names) == 7
    for name in names:
        assert parse_tei(load_tei(name)).figures, name
