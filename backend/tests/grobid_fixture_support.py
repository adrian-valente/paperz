"""Loading recorded GROBID TEI fixtures from the public and the private manifests.

The public fixtures live in ``tests/fixtures/grobid/`` (listed in
``tests/fixtures/grobid.manifest.json``); material whose licence forbids redistribution lives in
``tests/fixtures_private/grobid/`` (listed in ``tests/fixtures_private/grobid.manifest.json``,
absent from the public repository — tests on it are marked ``@pytest.mark.private_fixtures`` and
skipped there). :func:`grobid_params` parametrizes a test over both sets, so every behaviour is
checked on the public fixtures and, in the private repository, again on the real material.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from lxml import etree

from paperz.contracts.parsing import ParsedDocument
from paperz.parsing.tei import parse_tei
from tests.fixture_support import PRIVATE_FIXTURES_DIR

FIXTURES_DIR = Path(__file__).parent / "fixtures"
PUBLIC_MANIFEST_PATH = FIXTURES_DIR / "grobid.manifest.json"
PRIVATE_MANIFEST_PATH = PRIVATE_FIXTURES_DIR / "grobid.manifest.json"

PUBLIC_MANIFEST: dict[str, Any] = json.loads(PUBLIC_MANIFEST_PATH.read_text())
PRIVATE_MANIFEST: dict[str, Any] = {"fixtures": {}}
if PRIVATE_MANIFEST_PATH.is_file():
    PRIVATE_MANIFEST = json.loads(PRIVATE_MANIFEST_PATH.read_text())


def public_fixture_names() -> list[str]:
    return sorted(PUBLIC_MANIFEST["fixtures"])


def private_fixture_names() -> list[str]:
    return sorted(PRIVATE_MANIFEST.get("fixtures", {}))


def _entry(name: str) -> tuple[Path, dict[str, Any]]:
    fixtures: dict[str, Any] = PUBLIC_MANIFEST["fixtures"]
    if name in fixtures:
        return FIXTURES_DIR / "grobid", fixtures[name]
    private: dict[str, Any] = PRIVATE_MANIFEST.get("fixtures", {})
    if name in private:
        return PRIVATE_FIXTURES_DIR / "grobid", private[name]
    raise KeyError(f"no GROBID fixture named {name!r} in either manifest")


def load_tei(name: str) -> str:
    """The raw TEI XML of one recorded fixture (public or private)."""
    tei_dir, entry = _entry(name)
    return (tei_dir / str(entry["file"])).read_text()


def load(name: str) -> tuple[ParsedDocument, etree._Element]:
    """The parsed document and the raw XML root of one recorded fixture."""
    tei = load_tei(name)
    return parse_tei(tei), etree.fromstring(tei.encode("utf-8"))


def grobid_params() -> list[Any]:
    """pytest params over every recorded fixture: public ones plain, private ones marked."""
    params = [pytest.param(name, id=name) for name in public_fixture_names()]
    params += [
        pytest.param(name, id=f"{name} [private]", marks=pytest.mark.private_fixtures)
        for name in private_fixture_names()
    ]
    return params
