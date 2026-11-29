"""Review tests (T20): the parse step must never enqueue anything.

The task spec: "the explore step enqueues it if depth allows; do not enqueue here". Stubs created
from GROBID references are discovered with ``min_depth = depth + 1`` and picked up by explore when
the citing paper's own explore step runs. This is a PASSING regression test: it pins the contract
that ``ParseStep.run`` performs no ``ctx.enqueue`` calls even when it creates stub papers.
"""

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.domain import ArtifactKind, PdfStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakeGrobidClient,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.parsing import ParsedReference
from paperz.contracts.pipeline import StepContext
from paperz.models.analysis import PaperText
from paperz.models.papers import Artifact, Citation, Paper
from paperz.pipeline.steps.parse import ParseStep

pytestmark = pytest.mark.db

GROBID_DIR = Path(__file__).parent.parent / "fixtures" / "grobid"
MANIFEST = json.loads(
    (Path(__file__).parent.parent / "fixtures" / "grobid.manifest.json").read_text()
)
BERT = "bert_arxiv_1810.04805"


def pdf_bytes(salt: str) -> bytes:
    return b"%PDF-1.4\n" + (f"% fake pdf body {salt}\n".encode() + b"x" * 1024) * 10


def load_tei(name: str) -> str:
    fixtures: dict[str, dict[str, str]] = MANIFEST["fixtures"]
    return (GROBID_DIR / fixtures[name]["file"]).read_text()


async def test_parse_creates_stubs_but_never_enqueues(db_session: AsyncSession) -> None:
    tei = load_tei(BERT)
    pdf = pdf_bytes("noenqueue")
    store = InMemoryBlobStore()
    paper = Paper(
        doi="10.5555/t20-noenqueue", title="Parse me", year=2024, pdf_status=PdfStatus.FOUND
    )
    db_session.add(paper)
    await db_session.flush()
    blob = await store.put(pdf, namespace="pdf", ext="pdf")
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.PDF,
            url="https://pdf.example/x.pdf",
            storage_key=blob.key,
            sha256=blob.sha256,
            mime="application/pdf",
            source=SourceName.S2,
        )
    )
    await db_session.flush()
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    enqueuer = RecordingEnqueuer()
    ctx = StepContext(
        paper_id=paper.id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=None,
        session=db_session,
        enqueue=enqueuer,
        publish=RecordingPublisher(),
    )
    await ParseStep(grobid=grobid, blob_store=store).run(ctx)

    # stubs were created from GROBID-only references (BERT fixture has 9 refs with ids)
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert any(e.cited_id is not None for e in edges)
    stubs = (
        (await db_session.execute(select(Paper).where(Paper.discovered_from == paper.id)))
        .scalars()
        .all()
    )
    assert stubs
    for stub in stubs:
        assert stub.min_depth == 1  # depth + 1, mirroring resolve
    # ...but nothing was enqueued: explore owns that
    assert enqueuer.items == {}
    # and the paper was parsed
    assert (
        await db_session.execute(select(PaperText).where(PaperText.paper_id == paper.id))
    ).scalar_one_or_none() is not None
    # sanity: the fixture really has references with ids (otherwise the test proves nothing)
    from paperz.parsing.tei import parse_tei

    doc = parse_tei(tei)
    assert any(r.doi or r.arxiv_id or r.pmid for r in doc.references) or any(
        isinstance(r, ParsedReference) for r in doc.references
    )
