"""PDF parsing: the GROBID client and the TEI parser (design §4.2, §6.4; sprint-2 task T15).

- :mod:`paperz.parsing.client` — :class:`~paperz.parsing.client.GrobidHttpClient`, the async
  implementation of ``contracts.parsing.GrobidClient`` (httpx against ``settings.grobid_url``,
  retries on busy/down, ``GrobidUnavailable`` to defer / ``GrobidRejected`` to fail).
- :mod:`paperz.parsing.tei` — :func:`~paperz.parsing.tei.parse_tei`, TEI XML ->
  ``contracts.parsing.ParsedDocument`` (sections, references, citation mentions with pages).
- :mod:`paperz.parsing.sections` — heading -> ``SectionKind`` heuristics.

``paperz.devtools.record_grobid`` records TEI fixtures from a live GROBID by hand; tests only
ever use the recorded fixtures under ``backend/tests/fixtures/grobid/``.
"""

from paperz.parsing.client import GrobidHttpClient, build_grobid_client
from paperz.parsing.sections import classify_heading
from paperz.parsing.tei import parse_tei

__all__ = ["GrobidHttpClient", "build_grobid_client", "classify_heading", "parse_tei"]
