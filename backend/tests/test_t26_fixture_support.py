"""T26 test: ``fixture_support.build_fixture_index`` skips directories under
``tests/fixtures/`` that are not a :class:`SourceName` (e.g. ``grobid/``, which will hold
recorded TEI documents, not HTTP response envelopes) instead of raising ``ValueError``.
"""

import json
from pathlib import Path

import pytest

from paperz.contracts.domain import SourceName
from tests import fixture_support
from tests.fixture_support import build_fixture_index, fixture_key_of_envelope


@pytest.fixture
def fixtures_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in fixtures root: one source dir, one non-source dir (``grobid``), one file."""
    (tmp_path / "s2").mkdir()
    (tmp_path / "s2" / "paper.json").write_text(
        json.dumps(
            {
                "request": {
                    "method": "GET",
                    "url": "https://api.semanticscholar.org/graph/v1/paper/x",
                },
                "response": {"status": 200, "content_type": "application/json", "body": "{}"},
                "note": "hand-written",
            }
        )
    )
    (tmp_path / "grobid").mkdir()
    (tmp_path / "grobid" / "tei.xml").write_text("<TEI/>")  # not a JSON envelope
    (tmp_path / "grobid" / "paper.json").write_text("not json at all")
    (tmp_path / "manifest.json").write_text("{}")
    monkeypatch.setattr(fixture_support, "FIXTURES_DIR", tmp_path)
    return tmp_path


def test_build_fixture_index_skips_non_source_directories(fixtures_dir: Path) -> None:
    index = build_fixture_index()
    assert len(index) == 1
    (envelope,) = index.values()
    assert envelope["response"]["status"] == 200

    # Filtering by source works the same way (this is where the ValueError used to come from).
    assert build_fixture_index([SourceName.S2]) == index
    assert build_fixture_index([SourceName.CROSSREF]) == {}


def test_fixture_key_of_envelope_still_works() -> None:
    envelope = {
        "request": {"method": "GET", "url": "https://api.crossref.org/works/10.1%2Fx?mailto=a@b.c"},
        "response": {"status": 200, "content_type": "application/json", "body": "{}"},
    }
    key = fixture_key_of_envelope(envelope)
    assert key[0] == "api.crossref.org"
    assert key[2] == "/works/10.1%2Fx"
    assert key[3] == ()  # the mailto param is scrubbed
