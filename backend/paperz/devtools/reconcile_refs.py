"""Re-run the R6 reference reconciliation on every parsed library paper, from its stored TEI
(dry run or apply). **Never touches the network** — pure database + blob-store + response-cache
work, safe to run against the live database by hand:

    uv run python -m paperz.devtools.reconcile_refs --dry-run [--paper <uuid>] [--db-url URL]
    uv run python -m paperz.devtools.reconcile_refs --apply  [--paper <uuid>] [--db-url URL]

For every **parsed** library paper (a ``paper_texts`` row; the raw TEI is read from the blob
store) the tool re-runs the reconciliation of Semantic Scholar's reference list with GROBID's
``listBibl``:

- S2's reference list is read from the response cache (``s2:paper:<id>`` / ``s2:refs:<id>``),
  else reconstructed from the paper's current S2 edges — no HTTP;
- the deterministic plan (``paperz.references.triage``) is computed and applied: duplicate
  edges are merged (the linked edge keeps its link and gains GROBID's raw fields and contexts;
  classifications — human citation types included — are never dropped), artifact edges are
  deleted, invalid-identifier stubs are deleted with the same rule the verdict application
  uses (never processed, not a seed, no other citing edge, not added by a user), and the
  ambiguous items are recorded as pending ``reference_checks``.

The dry run executes exactly the same code path as ``--apply`` inside a transaction that is
rolled back afterwards, so its counts are the ACTUAL database changes the apply would make
(dry-run and apply always agree) and nothing is written. ``--apply`` commits and additionally
enqueues one ``reprocess`` item restricted to the ``check_references`` sub-step
(``steps=[analyze]``, ``analysis_substeps=[check_references]``) for every affected paper, after
printing the count and a cost estimate of the ``check_references`` LLM calls themselves (pending
items x prompt size x the task model's price — not the full-analysis median). The integrator
runs this on the live database (dry run first, then apply); tests run it on the test database
through :func:`run`.

Rehearsal flag (never in production): ``--simulate-verdicts VERDICT [--simulate-basis BASIS]``
applies one fake verdict to every pending check through the production
:func:`paperz.references.apply.apply_verdict` path (no LLM). R6c: a simulated ``different_work``
states the fake ``basis`` (default ``contradicting_written_entry`` - the basis the deterministic
guard limits; ``--simulate-basis implausible_candidate`` gives the unlink ceiling), and the report
counts how many simulated verdicts kept the link because the basis did not allow unlinking.

"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.reprocess import enqueue_reprocess
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import QueueItemKind
from paperz.contracts.pipeline import StepName
from paperz.contracts.repos import CacheRepo
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import PgCacheRepo
from paperz.models.analysis import PaperText
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.models.references import ReferenceCheck
from paperz.parsing.tei import parse_tei
from paperz.pipeline.references import apply_grobid_references
from paperz.queue.service import OPEN_STATES
from paperz.references.apply import maybe_delete_stub
from paperz.references.checks import supersede_stale_pending_checks
from paperz.references.identifiers import is_valid_arxiv_id, is_valid_doi
from paperz.references.reconcile import load_s2_refs, reconcile_s2_edges
from paperz.references.triage import plan_reconciliation

__all__ = ["PaperReport", "ReconciliationReport", "format_report", "main", "reconcile_paper", "run"]


@dataclass
class PaperReport:
    """What one paper's reconciliation found (and, with ``applied``, changed)."""

    paper_id: UUID
    applied: bool = False
    references: int = 0
    artifacts_dropped: int = 0
    checks_recorded: int = 0
    s2_merged: int = 0
    s2_noise_dropped: int = 0
    invalid_stubs_deleted: int = 0
    enqueued: bool = False
    samples: list[str] = field(default_factory=list)


@dataclass
class ReconciliationReport:
    """The whole pass."""

    applied: bool = False
    papers_scanned: int = 0
    papers_changed: int = 0
    papers: list[PaperReport] = field(default_factory=list)
    artifacts_dropped: int = 0
    checks_recorded: int = 0
    s2_merged: int = 0
    s2_noise_dropped: int = 0
    invalid_stubs_deleted: int = 0
    enqueued: int = 0
    verdicts_simulated: int = 0
    """R6b: fake verdicts applied through ``apply_verdict`` (``--simulate-verdicts``)."""
    verdicts_link_kept: int = 0
    """R6c: simulated ``different_work`` verdicts whose basis did not allow unlinking - the S2
    link stayed (recorded only)."""
    estimated_cost_usd: float = 0.0
    estimate_basis: str = ""
    samples: list[str] = field(default_factory=list)


async def _invalid_identifier_stubs(
    session: AsyncSession, citing_id: UUID, *, apply: bool
) -> list[Paper]:
    """Stub papers whose stored DOI/arXiv id is invalid (created before R6 from a table number
    read as a DOI). In apply mode the artifact edges from this citing paper to the stub are
    deleted first, then the stub goes through the same deletion rule as a verdict application
    (:func:`paperz.references.apply.maybe_delete_stub`): never processed, not a seed, no other
    citing edge, not added by a user. In dry-run mode nothing is written — the candidates are
    only counted."""
    rows = (
        (
            await session.execute(
                select(Paper).where(
                    (Paper.doi.is_not(None) | Paper.arxiv_id.is_not(None)),
                    Paper.discovered_from.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    out: list[Paper] = []
    for stub in rows:
        if (stub.doi is not None and not is_valid_doi(stub.doi)) or (
            stub.arxiv_id is not None and not is_valid_arxiv_id(stub.arxiv_id)
        ):
            pass  # an invalid identifier is present: a pre-R6 junk-id stub
        else:
            continue
        if stub.is_seed or stub.added_by is not None:
            continue
        if stub.status.value != "queued" or stub.last_completed_step is not None:
            continue
        other_edges = (
            await session.execute(
                select(func.count())
                .select_from(Citation)
                .where(Citation.cited_id == stub.id, Citation.citing_id != citing_id)
            )
        ).scalar_one()
        if other_edges > 0:
            continue
        if apply:
            # the artifact edges from this paper to the invalid-identifier stub go first
            edges = (
                (
                    await session.execute(
                        select(Citation).where(
                            Citation.citing_id == citing_id, Citation.cited_id == stub.id
                        )
                    )
                )
                .scalars()
                .all()
            )
            for edge in edges:
                await session.delete(edge)
            await session.flush()
            if await maybe_delete_stub(session, stub.id, citing_id=citing_id):
                out.append(stub)
        else:
            out.append(stub)
    return out


async def _delete_stored_artifact_edges(session: AsyncSession, citing_id: UUID) -> int:
    """Delete raw edges of a previous parse that are stored parsing artifacts (a table row with
    no authors/year/URL — the parser drops them now, so their old edges are cleaned here)."""
    from paperz.parsing.tei import looks_like_table_row

    edges = (
        (
            await session.execute(
                select(Citation).where(Citation.citing_id == citing_id, Citation.cited_id.is_(None))
            )
        )
        .scalars()
        .all()
    )
    from paperz.pipeline.references import created_edge_ids

    deleted = 0
    for edge in edges:
        text = edge.raw_reference or edge.raw_title or ""
        if (
            text
            and looks_like_table_row(text)
            and edge.raw_authors is None
            and edge.raw_year is None
            and edge.raw_url is None
        ):
            await session.delete(edge)
            if edge.id not in created_edge_ids(session):
                deleted += 1  # net change only (an edge created and dropped in the same run)
    if deleted:
        await session.flush()
    return deleted


async def reconcile_paper(
    session: AsyncSession,
    blob_store: BlobStore,
    cache: CacheRepo | None,
    paper: Paper,
    *,
    apply: bool = True,
    sample_limit: int = 5,
    enqueue: bool = True,
) -> PaperReport:
    """Reconcile one parsed paper (see the module docstring). The apply path always runs; the
    caller commits (apply) or rolls back (dry run — the CLI rolls the transaction back), so
    dry-run counts are the actual changes. ``apply`` only labels the report."""
    report = PaperReport(paper_id=paper.id, applied=apply)
    text_row = (
        await session.execute(select(PaperText).where(PaperText.paper_id == paper.id))
    ).scalar_one_or_none()
    if text_row is None or text_row.tei_storage_key is None:
        return report
    tei_bytes = await blob_store.get(text_row.tei_storage_key)
    doc = parse_tei(tei_bytes.decode("utf-8"))
    report.references = len(doc.references)
    s2_refs = await load_s2_refs(cache, session, paper)
    plan = plan_reconciliation(doc.references, s2_refs)
    # A re-run of the reconciliation supersedes only the pending checks the new plan no longer
    # routes to the LLM check (the full supersede is the parse step's job) — so a second run
    # finds the same pending rows unchanged and is a no-op.
    await supersede_stale_pending_checks(session, paper.id, set(plan.check_item_keys))

    # samples are labelled with the change kind and the citing paper
    for item in plan.grobid:
        if item.drop and len(report.samples) < sample_limit:
            report.samples.append(
                f"[artifact-drop] paper {paper.id} {item.key}: "
                f"title={item.ref.title!r} authors={item.ref.authors[:3]}"
            )
    for s2_item in plan.s2:
        if len(report.samples) >= sample_limit:
            break
        if s2_item.check is not None:
            report.samples.append(
                f"[check:{s2_item.check.value}] paper {paper.id} {s2_item.key}: "
                f"title={s2_item.ref.title!r}"
            )
        elif s2_item.drop:
            report.samples.append(
                f"[noise-drop] paper {paper.id} {s2_item.key}: title={s2_item.ref.title!r}"
            )

    ref_stats = await apply_grobid_references(
        session,
        citing=paper,
        doc=doc,
        depth=paper.min_depth,
        plan=plan,
        supersede_pending=False,
    )
    s2_stats = await reconcile_s2_edges(
        session, citing=paper, doc=doc, s2_refs=s2_refs, plan=plan, depth=paper.min_depth
    )
    report.artifacts_dropped = ref_stats.artifacts_dropped + await _delete_stored_artifact_edges(
        session, paper.id
    )
    report.checks_recorded = ref_stats.checks_recorded + s2_stats.checks_recorded
    report.s2_merged = s2_stats.merged_into_grobid + s2_stats.duplicate_edges_merged
    report.s2_noise_dropped = s2_stats.noise_dropped
    deleted = await _invalid_identifier_stubs(session, paper.id, apply=True)
    report.invalid_stubs_deleted = len(deleted)
    pending = (
        await session.execute(
            select(ReferenceCheck.id).where(
                ReferenceCheck.citing_id == paper.id, ReferenceCheck.state == "pending"
            )
        )
    ).all()
    if pending and enqueue:
        already = (
            await session.execute(
                select(QueueItem.id).where(
                    QueueItem.paper_id == paper.id,
                    QueueItem.kind == QueueItemKind.REPROCESS.value,
                    QueueItem.state.in_(OPEN_STATES),
                )
            )
        ).first()
        if already is None:
            await enqueue_reprocess(
                session,
                paper_id=paper.id,
                depth=paper.min_depth,
                steps=[StepName.ANALYZE],
                enqueued_by=None,
                substeps=[AnalysisSubstepName.CHECK_REFERENCES],
            )
            report.enqueued = True  # only newly enqueued items count as a change
    await session.flush()
    return report


async def run(
    session: AsyncSession,
    blob_store: BlobStore,
    cache: CacheRepo | None,
    *,
    apply: bool = True,
    paper_id: UUID | None = None,
    sample_limit: int = 10,
    simulate_verdicts: str | None = None,
    simulate_basis: str | None = None,
) -> ReconciliationReport:
    """The whole pass over every parsed library paper (see the module docstring). The apply
    path always runs (the caller commits or rolls back); the report counts the actual changes.
    ``apply`` only labels the report. ``simulate_basis`` (R6c) is the fake ``basis`` the
    simulated ``different_work`` verdicts state (default: ``contradicting_written_entry`` -
    the basis the deterministic guard limits)."""
    report = ReconciliationReport(applied=apply)
    stmt = select(Paper).join(PaperText, PaperText.paper_id == Paper.id).order_by(Paper.created_at)
    if paper_id is not None:
        stmt = (
            select(Paper)
            .where(Paper.id == paper_id)
            .join(PaperText, PaperText.paper_id == Paper.id)
        )
    papers = (await session.execute(stmt)).scalars().all()
    report.papers_scanned = len(papers)
    for paper in papers:
        paper_report = await reconcile_paper(
            session,
            blob_store,
            cache,
            paper,
            apply=apply,
            sample_limit=sample_limit,
        )
        report.papers.append(paper_report)
        if (
            paper_report.artifacts_dropped
            or paper_report.checks_recorded
            or paper_report.s2_merged
            or paper_report.s2_noise_dropped
            or paper_report.invalid_stubs_deleted
        ):
            report.papers_changed += 1
        report.artifacts_dropped += paper_report.artifacts_dropped
        report.checks_recorded += paper_report.checks_recorded
        report.s2_merged += paper_report.s2_merged
        report.s2_noise_dropped += paper_report.s2_noise_dropped
        report.invalid_stubs_deleted += paper_report.invalid_stubs_deleted
        report.enqueued += 1 if paper_report.enqueued else 0
        report.samples.extend(paper_report.samples[: max(0, sample_limit - len(report.samples))])
    if simulate_verdicts is not None:
        report.verdicts_simulated, report.verdicts_link_kept = await _simulate_verdicts(
            session, [p.id for p in papers], simulate_verdicts, simulate_basis
        )
    report.estimated_cost_usd, report.estimate_basis = await _estimate_check_call_cost(
        session, report.checks_recorded
    )
    return report


async def _simulate_verdicts(
    session: AsyncSession, paper_ids: list[UUID], verdict_name: str, basis_name: str | None = None
) -> tuple[int, int]:
    """Apply one fake verdict to every pending check of the given papers through the production
    :func:`paperz.references.apply.apply_verdict` path (rehearsal only - no LLM). R6c:
    ``basis_name`` is the fake ``basis`` a ``different_work`` states (default
    ``contradicting_written_entry``, the basis the deterministic guard limits; pass
    ``implausible_candidate`` for the ceiling). Returns ``(verdicts applied, link kept)`` - the
    simulated ``different_work`` verdicts whose basis did not allow unlinking the link_check."""
    from paperz.contracts.references import (
        DifferentWorkBasis,
        ReferenceCheckVerdict,
    )
    from paperz.references.apply import apply_verdict
    from paperz.references.checks import pending_checks

    try:
        verdict = ReferenceCheckVerdict(verdict_name)
    except ValueError as exc:
        raise ValueError(
            f"unknown verdict {verdict_name!r}; expected one of "
            f"{[v.value for v in ReferenceCheckVerdict]}"
        ) from exc
    basis = basis_name
    if basis is None and verdict is ReferenceCheckVerdict.DIFFERENT_WORK:
        basis = DifferentWorkBasis.CONTRADICTING_WRITTEN_ENTRY.value
    if basis is not None:
        try:
            basis = DifferentWorkBasis(basis).value
        except ValueError as exc:
            raise ValueError(
                f"unknown basis {basis!r}; expected one of {[b.value for b in DifferentWorkBasis]}"
            ) from exc
    applied = 0
    link_kept = 0
    for paper_id in paper_ids:
        for row in await pending_checks(session, paper_id):
            result = await apply_verdict(
                session,
                row,
                verdict=verdict,
                basis=basis,
                work_kind="other",
                confidence=1.0,
                reason=f"simulated {verdict.value} (rehearsal)",
                model="fake",
                prompt_version="simulation",
            )
            applied += 1
            if result.link_kept:
                link_kept += 1
    if applied:
        await session.flush()
    return applied, link_kept


#: Rough token counts of one ``check_references`` item in the prompt (reference + candidate
#: fields) and its answer, used for the cost estimate.
EST_INPUT_TOKENS_PER_ITEM = 400
EST_OUTPUT_TOKENS_PER_ITEM = 80
#: Fallback USD per pending item when the task model has no known price.
FALLBACK_COST_PER_ITEM_USD = 0.002


async def _estimate_check_call_cost(session: AsyncSession, pending_items: int) -> tuple[float, str]:
    """The cost estimate of the ``check_references`` calls themselves (not the full-analysis
    median): pending items x per-item prompt/answer tokens, priced with the task model's price
    (``llm.prices`` override, else LiteLLM's table; a documented fallback per item when the
    model has no known price)."""
    from paperz.contracts.domain import LlmTask, SettingKey
    from paperz.contracts.llm import DEFAULT_LLM_MODEL
    from paperz.llm.cost import cost_usd
    from paperz.models.ops import Setting

    if pending_items == 0:
        return 0.0, "no pending checks"
    models_row = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.LLM_MODELS))
    ).scalar_one_or_none()
    model = DEFAULT_LLM_MODEL
    if isinstance(models_row, dict):
        model = models_row.get(LlmTask.CHECK_REFERENCES.value, DEFAULT_LLM_MODEL)
    prices_row = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.LLM_PRICES))
    ).scalar_one_or_none()
    from paperz.llm.settings import ModelPrice

    prices = (
        {
            str(k): ModelPrice(
                input_per_mtok=float(v["input_per_mtok"]),
                output_per_mtok=float(v["output_per_mtok"]),
            )
            for k, v in (prices_row or {}).items()
            if isinstance(v, dict) and "input_per_mtok" in v and "output_per_mtok" in v
        }
        if isinstance(prices_row, dict)
        else {}
    )
    input_tokens = pending_items * EST_INPUT_TOKENS_PER_ITEM + 300
    output_tokens = pending_items * EST_OUTPUT_TOKENS_PER_ITEM
    cost = cost_usd(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        prices=prices,
    )
    if cost is None:
        return (
            pending_items * FALLBACK_COST_PER_ITEM_USD,
            f"{pending_items} pending check item(s) x {FALLBACK_COST_PER_ITEM_USD} USD "
            f"fallback per item (model {model} has no known price)",
        )
    return (
        cost,
        f"{pending_items} pending check item(s), ~{input_tokens} input + {output_tokens} output "
        f"tokens on {model}: {cost:.4f} USD",
    )


def format_report(report: ReconciliationReport) -> str:
    """The human-readable dry-run/apply output: counts per change type, the estimate, samples."""
    lines = [
        f"reconcile_refs ({'APPLY' if report.applied else 'DRY RUN'}): "
        f"{report.papers_scanned} parsed paper(s) scanned, {report.papers_changed} changed",
        f"  artifact edges dropped:        {report.artifacts_dropped}",
        f"  pending checks recorded:       {report.checks_recorded}",
        f"  duplicate edges merged:        {report.s2_merged}",
        f"  id-less noise entries dropped: {report.s2_noise_dropped}",
        f"  invalid-identifier stubs gone: {report.invalid_stubs_deleted}",
        f"  check_references reprocess items enqueued: {report.enqueued}",
        f"  fake verdicts applied (--simulate-verdicts): {report.verdicts_simulated}",
        f"  simulated different_work kept the link (basis not allowed): "
        f"{report.verdicts_link_kept}",
        f"  cost estimate: {report.estimated_cost_usd:.4f} USD ({report.estimate_basis})",
    ]
    if report.samples:
        lines.append("  sample:")
        lines.extend(f"    {sample}" for sample in report.samples)
    if not report.applied:
        lines.append("  (dry run: executed in a rolled-back transaction; nothing was written)")
    return "\n".join(lines)


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    blob_store = create_blob_store(settings)
    cache = PgCacheRepo(sessionmaker)
    try:
        # The dry run executes the exact apply path inside a transaction that is rolled back,
        # so its counts are the actual changes and nothing is written; --apply commits.
        async with engine.connect() as conn:
            tr = await conn.begin()
            session = AsyncSession(bind=conn, join_transaction_mode="create_savepoint")
            try:
                paper_id = UUID(args.paper) if args.paper else None
                report = await run(
                    session,
                    blob_store,
                    cache,
                    apply=args.apply,
                    paper_id=paper_id,
                    sample_limit=args.sample,
                    simulate_verdicts=args.simulate_verdicts,
                    simulate_basis=args.simulate_basis,
                )
                if args.apply:
                    await tr.commit()
                else:
                    await tr.rollback()
            finally:
                await session.close()
        print(format_report(report))
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="report only")
    mode.add_argument("--apply", dest="apply", action="store_true", help="write the changes")
    parser.add_argument("--paper", default=None, help="restrict to this citing paper (uuid)")
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    parser.add_argument("--sample", type=int, default=10, help="sample lines (default 10)")
    parser.add_argument(
        "--simulate-verdicts",
        choices=["same_work", "different_work", "not_a_reference"],
        default=None,
        help="rehearsal only: apply this fake verdict to every pending check through "
        "apply_verdict (no LLM)",
    )
    parser.add_argument(
        "--simulate-basis",
        choices=[
            "contradicting_written_entry",
            "implausible_candidate",
            "none",
        ],
        default=None,
        help="R6c: the fake basis a simulated different_work states (default: "
        "contradicting_written_entry - the basis the deterministic guard limits; "
        "implausible_candidate gives the unlink ceiling)",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
