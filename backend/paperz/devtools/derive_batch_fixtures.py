"""Derive the S2 ``POST /paper/batch`` fixture *with embedded references* from the recorded
single-paper and ``/references`` fixtures (task B1, item 7).

The live S2 API was **not** re-recorded for this (no key in this environment, and S2 throttles):
the batch-with-references response is derived deterministically from what T3 already recorded:

- each requested id's paper object comes from its recorded ``GET /graph/v1/paper/{id}``
  fixture (fields = the plain paper fields);
- when the batch's ``fields`` include ``references.*``, each paper object additionally carries a
  ``"references"`` list of **bare** paper objects (the shape the Graph API uses for embedded
  references), taken from the recorded ``GET /paper/{id}/references`` fixture for that id
  (``data[].citedPaper``) when one exists — e.g. arXiv:1706.03762 — and set to ``null`` (elided)
  otherwise — e.g. DOI:10.1038/nature12373, for which no references fixture was recorded.

Run from ``backend/``:

    python -m paperz.devtools.derive_batch_fixtures

The output is written next to the recorded fixtures as
``tests/fixtures/s2/POST_..._paper_batch_fields_..._<sha1>.json`` with a ``"note"`` marking it as
derived, and is idempotent (same input -> same bytes).
"""

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from paperz.devtools.record_fixtures import FixtureRecorder
from paperz.sources.semantic_scholar import BASE_URL, BATCH_FIELDS

S2_HOST = "api.semanticscholar.org"
S2_GRAPH_PREFIX = "/graph/v1/paper/"

DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures"

#: The ids the derived batch fixture answers, in this order (the requests the existing tests
#: make: ``get_papers([DOI:10.1038/nature12373, arXiv:1706.03762])``).
BATCH_IDS = ["DOI:10.1038/nature12373", "arXiv:1706.03762"]


def _load_s2_envelopes(fixtures_dir: Path) -> dict[str, dict[str, Any]]:
    """path -> envelope, for every recorded S2 GET fixture under ``fixtures_dir/s2``."""
    out: dict[str, dict[str, Any]] = {}
    for path in sorted((fixtures_dir / "s2").glob("*.json")):
        envelope = json.loads(path.read_text())
        parts = urlsplit(envelope["request"]["url"])
        if parts.hostname == S2_HOST and envelope["request"]["method"] == "GET":
            out[parts.path] = envelope
    return out


def derive_batch_body(
    envelopes: dict[str, dict[str, Any]], ids: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build the derived batch response body for ``ids`` plus the list of source fixtures used."""
    body: list[dict[str, Any]] = []
    sources: list[str] = []
    for paper_id in ids:
        paper_path = f"{S2_GRAPH_PREFIX}{paper_id}"
        paper_envelope = envelopes.get(paper_path)
        if paper_envelope is None:
            raise SystemExit(f"no recorded single-paper fixture for {paper_path}")
        paper = json.loads(paper_envelope["response"]["body"])
        sources.append(f"{paper_path} (paper object)")
        refs_envelope = envelopes.get(f"{paper_path}/references")
        if refs_envelope is not None:
            refs_body = json.loads(refs_envelope["response"]["body"])
            data = refs_body.get("data") if isinstance(refs_body, dict) else None
            if isinstance(data, list):
                # Embedded references are bare paper objects (no citedPaper wrapper).
                paper["references"] = [
                    item["citedPaper"]
                    for item in data
                    if isinstance(item, dict) and isinstance(item.get("citedPaper"), dict)
                ]
                sources.append(
                    f"{paper_path}/references (embedded references, {len(data)} entries)"
                )
            else:
                paper["references"] = None
        else:
            # No recorded reference list for this id: S2 elides embedded references as null.
            paper["references"] = None
        body.append(paper)
    return body, sources


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help="fixture directory (default: backend/tests/fixtures)",
    )
    parser.add_argument(
        "--ids",
        nargs="+",
        default=BATCH_IDS,
        help="the paper ids the derived batch fixture answers, in order",
    )
    args = parser.parse_args(argv)

    envelopes = _load_s2_envelopes(args.fixtures)
    body, sources = derive_batch_body(envelopes, args.ids)

    query = f"fields={quote(BATCH_FIELDS, safe='')}"
    url = f"{BASE_URL}/paper/batch?{query}"
    envelope: dict[str, Any] = {
        "request": {"method": "POST", "url": url},
        "response": {
            "status": 200,
            "content_type": "application/json",
            "body": json.dumps(body, indent=2) + "\n",
        },
        "note": (
            "DERIVED (not recorded live): batch-with-references response for ids "
            f"{args.ids}, built by paperz.devtools.derive_batch_fixtures from the recorded "
            f"fixtures: {'; '.join(sources)}. nature12373-style ids without a recorded "
            'references fixture get "references": null (elided).'
        ),
    }
    filename = FixtureRecorder._slug("POST", url)
    out = args.fixtures / "s2" / filename
    out.write_text(json.dumps(envelope, indent=2) + "\n")
    response_body: str = envelope["response"]["body"]
    print(f"wrote {out} ({len(body)} entries, {len(response_body)} chars)")
    print(f"  note: {envelope['note']}")
    # Sanity: the derived body must parse through the client's own parser.
    from paperz.sources.semantic_scholar import _to_source_paper

    for entry in body:
        paper = _to_source_paper(entry)
        refs = paper.references
        n_refs = None if refs is None else len(refs)
        print(f"  {paper.ids.doi or paper.ids.arxiv_id}: references={n_refs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
