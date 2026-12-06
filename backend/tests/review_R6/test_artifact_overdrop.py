"""Review tests (R6): the artifact filter must not drop genuine references, and the
re-parse cleanup of artifact edges must not delete genuine raw edges by containment.

The task spec asks to look at short real titles ("Attention is all you need", "GPT-4
technical report", "Gemini", "Llama 2", "Adam", single-word software names with a URL),
books, reports, references with only a URL.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.parsing import ParsedDocument, ParsedReference
from paperz.models.papers import Citation, Paper
from paperz.parsing.tei import parse_tei
from paperz.pipeline.references import apply_grobid_references
from paperz.references.artifacts import ArtifactDecision, triage_grobid_reference


def _ref(
    title: str | None,
    authors: list[str] | None = None,
    year: int | None = None,
    url: str | None = None,
    doi: str | None = None,
    venue: str | None = None,
) -> ParsedReference:
    return ParsedReference(
        key="b0",
        title=title,
        authors=authors or [],
        year=year,
        doi=doi,
        arxiv_id=None,
        raw=title,
        venue=venue,
        url=url,
        pmid=None,
    )


# --- pure: genuine references survive the deterministic artifact filter ---------------------


@pytest.mark.parametrize(
    "ref",
    [
        _ref("Attention is all you need", ["A. Vaswani"], 2017),
        _ref("Attention is all you need"),  # no authors/year: gray, not dropped
        _ref("GPT-4 technical report", ["OpenAI"], 2023),
        _ref("Gemini", url="https://deepmind.google/gemini"),
        _ref("Llama 2", ["H. Touvron"], 2023),
        _ref("Adam", ["D. Kingma"], 2014),
        _ref("Adam", url="https://arxiv.org/abs/1412.6980"),
        _ref("The anatomy of a large-scale system", None, None, url="https://example.org/report"),
        _ref("Some Book Title", ["A. Author"], 2010, venue="Some Press"),
        _ref("A dataset of benchmarks", None, 2022, url="https://doi.org/10.5281/zenodo.1"),
    ],
)
def test_genuine_references_are_not_dropped(ref: ParsedReference) -> None:
    assert triage_grobid_reference(ref) is not ArtifactDecision.DROP, (
        f"genuine reference {ref.title!r} dropped"
    )


def test_bare_model_name_without_identity_is_dropped_or_gray() -> None:
    """A bare model tag with no authors/year/URL is at most gray (LLM check), never silently
    turned into an edge - and never a stub (no ids)."""
    decision = triage_grobid_reference(_ref("Qwen3-VL-Emb-8B"))
    assert decision in (ArtifactDecision.DROP, ArtifactDecision.GRAY)


# --- database: the re-parse artifact cleanup must not delete genuine raw edges -------------

_TEI_WITH_MODEL_TAG_ARTIFACT = """\
<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title type="main">Seed</title></titleStmt></fileDesc>
    <appInfo><application ident="GROBID" version="0.9.1"/></appInfo></teiHeader>
  <text><body><div><head>Body</head><p>We embed with Qwen3-VL-Emb-8B.</p></div>
  <div><head>References</head>
  <listBibl>
    <biblStruct xml:id="b9"><monogr><title>Qwen3-VL-Emb-8B</title></monogr></biblStruct>
    <biblStruct xml:id="b8"><monogr><title>et al. 2023</title></monogr>
      <note type="raw">et al. 2023</note></biblStruct>
  </listBibl></div></body></text>
</TEI>
"""


@pytest.mark.db
async def test_artifact_cleanup_keeps_genuine_raw_edge_containing_the_tag(
    db_session: AsyncSession,
) -> None:
    """A previous parse stored a genuine raw edge whose text mentions "et al. 2023"; a new
    parse drops the table-cell artifact "et al. 2023" (canonical 10 chars, above the 8-char
    guard). The cleanup's bidirectional containment must not delete the genuine edge just
    because the artifact's canonical text occurs inside it."""
    citing = Paper(title="Citing", status="ready")
    db_session.add(citing)
    await db_session.flush()
    genuine = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference="As shown by Smith et al. 2023 in the appendix, our method improves.",
        raw_title="As shown by Smith et al. 2023 in the appendix, our method improves.",
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(genuine)
    await db_session.flush()

    doc: ParsedDocument = parse_tei(_TEI_WITH_MODEL_TAG_ARTIFACT)
    assert any(r.title == "et al. 2023" for r in doc.references)
    await apply_grobid_references(db_session, citing=citing, doc=doc, depth=0)

    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert any(e.id == genuine.id for e in edges), (
        "the genuine raw edge containing the artifact fragment was deleted by the artifact cleanup"
    )
