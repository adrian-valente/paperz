"""Record GROBID TEI fixtures from a live GROBID service, by hand only.

Tests never talk to GROBID: they read the recorded TEI under ``tests/fixtures/grobid/`` (see
``manifest.json`` there). This script is the only place that produces those fixtures. Run it from
``backend/`` against a GROBID you are allowed to run (the live dev stack's GROBID is off-limits
to agents; the integrator records the fixtures):

    uv run python -m paperz.devtools.record_grobid \
        --grobid-url http://localhost:8070 \
        path/to/paper.pdf arxiv:1810.04805 \
        --out tests/fixtures/grobid

Each argument is either a local PDF path or ``arxiv:<id>`` (the PDF is downloaded from
arXiv). For every input the script calls the production client
(:class:`~paperz.parsing.client.GrobidHttpClient`, with the exact production form fields) and
writes ``<out>/<slug>.tei.xml`` plus an entry in the manifest — **the manifest is rewritten
after every recorded PDF** (and once more in ``finally``), so a later failure cannot orphan the
fixtures already recorded. A PDF GROBID rejects is reported and the run continues with the
rest, exiting 1 at the end if anything failed; a GROBID outage aborts the run (also exit 1).

The manifest lives at ``tests/fixtures/grobid.manifest.json`` — a top-level *file*, not inside
``<out>``: both ``tests/fixture_support.py`` and ``paperz.devtools.mock_sources`` scan
``tests/fixtures/<dir>/*.json`` as source-fixture envelopes and would choke on a non-envelope
JSON inside ``fixtures/grobid/``. Its shape:

    {"<slug>": {"file": "<slug>.tei.xml", "paper": ..., "source": "local path | arXiv <id>",
                "pdf_sha256": ..., "grobid_version": ..., "recorded_at": ..., "note": ...}}

("file" is relative to ``--out``.) The slug is derived from the file name or the identifier,
so re-recording the same paper overwrites its fixture.
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx

from paperz.contracts.parsing import GrobidRejected, GrobidUnavailable
from paperz.core.settings import Settings
from paperz.parsing.client import GrobidHttpClient

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "grobid"
DEFAULT_MANIFEST = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "grobid.manifest.json"
)
ARXIV_PDF_URL = "https://arxiv.org/pdf/{arxiv_id}"


def _slug(source: str) -> str:
    # Identifier arguments (arxiv:<id>, doi:<doi>) are slugged verbatim; file paths lose their
    # extension ("paper.pdf" -> "paper") so re-recording a PDF does not leave "_pdf" in the slug.
    raw = source if re.match(r"^[a-z]+:", source, re.IGNORECASE) else Path(source).stem
    slug = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").lower()
    return slug[:80] or "paper"


async def _load_pdf(arg: str, http: httpx.AsyncClient) -> tuple[bytes, str]:
    """Return ``(pdf_bytes, source_description)`` for a local path or ``arxiv:<id>``."""
    if arg.lower().startswith("arxiv:"):
        arxiv_id = arg.split(":", 1)[1].strip()
        url = ARXIV_PDF_URL.format(arxiv_id=quote(arxiv_id, safe=""))
        response = await http.get(url, follow_redirects=True, timeout=120.0)
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise RuntimeError(f"arXiv {arxiv_id} did not return a PDF")
        return response.content, f"arXiv {arxiv_id}"
    if re.match(r"^[a-z]+:", arg, re.IGNORECASE):
        raise RuntimeError(f"unsupported argument {arg!r}: pass a local PDF path or arxiv:<id>")
    path = Path(arg)
    data = await asyncio.to_thread(path.read_bytes)
    if not data.startswith(b"%PDF"):
        raise RuntimeError(f"{path} is not a PDF")
    return data, str(path)


async def amain(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pdfs", nargs="+", help="local PDF paths or arxiv:<id>")
    parser.add_argument(
        "--grobid-url",
        default=None,
        help="GROBID base URL (default: PAPERZ_GROBID_URL / settings.grobid_url)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args(argv)

    settings = Settings()
    grobid_url = args.grobid_url or settings.grobid_url
    args.out.mkdir(parents=True, exist_ok=True)
    manifest_path = args.manifest
    manifest = (
        json.loads(await asyncio.to_thread(manifest_path.read_text))
        if manifest_path.exists()
        else {"fixtures": {}}
    )
    manifest.setdefault("recorded_by", "paperz.devtools.record_grobid (live GROBID, by hand only)")
    manifest.setdefault(
        "request",
        {
            "endpoint": "POST /api/processFulltextDocument",
            "form": {
                "consolidateHeader": "0",
                "consolidateCitations": "0",
                "segmentSentences": "1",
                "teiCoordinates": ["s", "ref", "head"],
            },
        },
    )

    async def write_manifest() -> None:
        await asyncio.to_thread(manifest_path.write_text, json.dumps(manifest, indent=2) + "\n")
        print(f"manifest updated: {manifest_path}")

    failed = False
    async with httpx.AsyncClient() as http:
        grobid = GrobidHttpClient(grobid_url)
        try:
            for arg in args.pdfs:
                pdf, source = await _load_pdf(arg, http)
                slug = _slug(arg)
                print(f"recording {slug} from {source} ({len(pdf)} bytes) via {grobid_url}")
                try:
                    result = await grobid.process_fulltext(pdf)
                except GrobidUnavailable as exc:
                    print(f"  GROBID unavailable: {exc}")
                    failed = True
                    break  # the service is down: stop the run
                except GrobidRejected as exc:
                    print(f"  GROBID rejected the PDF: {exc}")
                    failed = True
                    continue  # this file is bad: keep recording the rest
                tei_path = args.out / f"{slug}.tei.xml"
                await asyncio.to_thread(tei_path.write_text, result.tei)
                manifest["fixtures"][slug] = {
                    "file": tei_path.name,
                    "paper": source,
                    "source": source,
                    "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
                    "grobid_version": result.grobid_version,
                    "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "note": "recorded live by paperz.devtools.record_grobid with the manifest "
                    "request options",
                }
                # Rewrite the manifest after every recording so a later failure cannot
                # orphan fixtures that were already recorded.
                await write_manifest()
                print(
                    f"  wrote {tei_path} ({len(result.tei)} chars, grobid {result.grobid_version})"
                )
        finally:
            await grobid.aclose()
            await write_manifest()
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
