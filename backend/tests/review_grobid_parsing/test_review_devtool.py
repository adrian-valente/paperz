"""Tests for ``paperz.devtools.record_grobid``: manifest durability and argument slugs."""

import json
from pathlib import Path

import pytest

from paperz.contracts.parsing import GrobidRejected, GrobidResult
from paperz.devtools import record_grobid
from paperz.devtools.record_grobid import _slug

PDF_A = b"%PDF-1.4 paper A"
PDF_B = b"%PDF-1.4 paper B"
TEI = '<?xml version="1.0"?><TEI xmlns="http://www.tei-c.org/ns/1.0"><text/></TEI>'


class FakeGrobid:
    """Succeeds for the first PDF, rejects the second."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.seen: list[bytes] = []

    async def process_fulltext(self, pdf: bytes) -> GrobidResult:
        self.seen.append(pdf)
        if pdf == PDF_B:
            raise GrobidRejected("GROBID rejected POST with HTTP 400: bad pdf")
        return GrobidResult(tei=TEI, grobid_version="0.9.1")

    async def aclose(self) -> None:
        return None


async def test_manifest_written_even_when_a_later_pdf_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recording several papers at once: if one PDF is rejected the script returns 1, but
    the TEI files already recorded and their manifest entries must not be lost (the manifest
    is rewritten after every recorded PDF)."""
    monkeypatch.setattr(record_grobid, "GrobidHttpClient", FakeGrobid)
    pdf_a = tmp_path / "paper_a.pdf"
    pdf_b = tmp_path / "paper_b.pdf"
    pdf_a.write_bytes(PDF_A)
    pdf_b.write_bytes(PDF_B)
    out = tmp_path / "grobid"
    manifest = tmp_path / "grobid.manifest.json"
    rc = await record_grobid.amain(
        [
            str(pdf_a),
            str(pdf_b),
            "--grobid-url",
            "http://grobid:8070",
            "--out",
            str(out),
            "--manifest",
            str(manifest),
        ]
    )
    assert rc == 1  # the run reports failure for paper B
    assert (out / "paper_a.tei.xml").exists()
    # The manifest must still describe the fixture that was recorded before the failure.
    data = json.loads(manifest.read_text()) if manifest.exists() else {}
    assert "paper_a" in data.get("fixtures", {}), (
        "manifest was never written: the recording of paper_a is orphaned"
    )


def test_slug_for_doi_argument_is_sane() -> None:
    """An identifier argument (``doi:<doi>``) is slugged verbatim into a safe file name: no
    extension stripping, no path separators."""
    slug = _slug("doi:10.1038/s41586-020-2797-9")
    assert slug == "doi_10_1038_s41586_020_2797_9"
    assert ".." not in slug and "/" not in slug
