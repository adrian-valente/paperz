"""The R6 reference-reconciliation eval over a fixture set (design §6.4; planning
2026-12-04-sprint-4.md, "Follow-up round R4-R7", eval set ``backend/tests/fixtures_private/
reference_eval/`` — the private benchmark built from a real library; the public export
keeps only the invented ``backend/tests/fixtures/reference_cases/``, which this tool also
runs on when given as a path argument).

    uv run python -m paperz.devtools.reference_eval            # deterministic triage metrics
    uv run python -m paperz.devtools.reference_eval --llm      # real LLM on the routed items
    uv run python -m paperz.devtools.reference_eval backend/tests/fixtures/reference_cases

Without ``--llm`` the tool loads every fixture paper, wraps its ``tei_list_bibl`` in a minimal
TEI document, re-runs the parser (so ``grobid:<key>`` items are addressed by GROBID's
``xml:id``), runs the deterministic layer (:func:`paperz.references.triage.plan_reconciliation`)
and prints the triage metrics: per paper how many items are dropped / kept / routed to the LLM
check, and the share routed to the LLM over all items (the eval tests assert a ceiling on it).
It then prints the **wrong_link payload check**: for every ``wrong_link`` label, whether
the check payload built by the *production* payload builder
(:func:`paperz.references.written.s2_check_payloads`) contains the label's ``same_as`` GROBID
entry among the written references - or the explicit no-written-evidence marker when the label
has no ``same_as``. It also prints the **correct_link link_check check**: for every
``correct_link`` label routed as a link_check, that the payload does NOT present the written
entry as a strong title match of the candidate (an unrelated nearest entry is expected - that
combination is what would unlink on a ``contradicting_written_entry`` basis).

The default fixture set lives in ``tests/fixtures_private/``, which the public export does not
contain; when it is absent the tool says so and exits without a stack trace (pass
``backend/tests/fixtures/reference_cases`` to run the public invented set).

With ``--llm`` the routed items are sent through the **real** ``check_references`` prompt
(``paperz.llm`` LiteLLM client, needs the user's key) and, per labelled item, one line is
printed: paper, item, kind, the written reference summary, the candidate summary, the expected
vs actual verdict and the model's reason - then the accuracy per verdict against the hand labels
in ``labels.jsonl``. The items are built by the same production payload builders the parse step
and the live sub-step use (``paperz.references.written``), one batched call per paper, so the
eval exercises exactly the payloads the live ``check_references`` sub-step sends. **Do not run
``--llm`` in CI or as an agent** - it is run by hand with the user's key. No database is
used for the fixtures themselves (the prompt repo / settings may come from one).
"""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import Any, cast

from paperz.contracts.parsing import ParsedDocument
from paperz.contracts.references import CHECKS_PER_CALL
from paperz.contracts.sources import SourceRef
from paperz.parsing.tei import parse_tei
from paperz.references.triage import Plan, plan_reconciliation
from paperz.references.written import (
    CheckPayloads,
    grobid_check_payloads,
    s2_check_payloads,
)

#: label verdict -> the LLM verdict the oracle answers.
VERDICT_BY_LABEL = {
    "reference": "same_work",
    "correct_link": "same_work",
    "duplicate_entry": "same_work",
    "wrong_link": "different_work",
    "noise": "not_a_reference",
    "not_a_reference": "not_a_reference",
}

__all__ = [
    "FIXTURES_DIR",
    "keep_link_payload_report",
    "load_fixtures",
    "load_labels",
    "main",
    "routed_check_items",
    "triage_metrics",
    "wrong_link_payload_report",
]

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures_private" / "reference_eval"
"""The default fixture set: the private benchmark (absent from the public export; pass a path
argument to ``main`` - e.g. ``backend/tests/fixtures/reference_cases`` - to run another set)."""


def _dir(fixtures_dir: Path | None) -> Path:
    return fixtures_dir if fixtures_dir is not None else FIXTURES_DIR


#: A minimal TEI document wrapping a ``<listBibl>`` fragment so ``parse_tei`` runs on it.
_TEI_WRAPPER = """\
<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc>
      <titleStmt><title type="main">{title}</title></titleStmt>
      <sourceDesc><biblStruct><monogr><title>{title}</title></monogr></biblStruct></sourceDesc>
    </fileDesc>
    <appInfo><application ident="GROBID" version="0.9.1"/></appInfo>
  </teiHeader>
  <text><body><div><head>References</head>{list_bibl}</div></body></text>
</TEI>
"""


def load_fixtures(fixtures_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Every ``papers/<name>.json`` fixture of the set, keyed by name."""
    directory = _dir(fixtures_dir)
    out: dict[str, dict[str, Any]] = {}
    for path in sorted((directory / "papers").glob("*.json")):
        out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return out


def load_labels(fixtures_dir: Path | None = None) -> list[dict[str, Any]]:
    """The hand-labelled items of the set's ``labels.jsonl``."""
    return [
        json.loads(line)
        for line in (_dir(fixtures_dir) / "labels.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _parsed_document(fixture: dict[str, Any]) -> ParsedDocument:
    """Re-run the parser on the fixture's ``tei_list_bibl`` wrapped in a minimal TEI document."""
    tei = _TEI_WRAPPER.format(title="eval fixture", list_bibl=fixture["tei_list_bibl"])
    return parse_tei(tei)


def _grobid_refs(fixture: dict[str, Any]) -> list[Any]:
    """The parser's references of the fixture (the eval addresses them by ``grobid:<xml:id>``)."""
    return _parsed_document(fixture).references


def _s2_refs(fixture: dict[str, Any]) -> list[SourceRef]:
    return [SourceRef.model_validate(item) for item in fixture["s2_refs"]]


def triage_metrics(fixtures_dir: Path | None = None) -> dict[str, Any]:
    """The deterministic triage metrics over all fixtures: per paper the counts of dropped /
    kept / routed items, plus the overall LLM-routed share (items routed / all items)."""
    per_paper: dict[str, dict[str, int]] = {}
    routed = 0
    total = 0
    for name, fixture in load_fixtures(fixtures_dir).items():
        plan = plan_reconciliation(_grobid_refs(fixture), _s2_refs(fixture))
        n_grobid = len(plan.grobid)
        n_s2 = len(plan.s2)
        dropped = sum(1 for item in plan.grobid if item.drop) + sum(
            1 for item in plan.s2 if item.drop
        )
        checks = len(plan.checks)
        per_paper[name] = {
            "grobid": n_grobid,
            "s2": n_s2,
            "dropped": dropped,
            "routed_to_llm": checks,
            "kept": n_grobid + n_s2 - dropped - checks,
        }
        routed += checks
        total += n_grobid + n_s2
    return {
        "per_paper": per_paper,
        "items": total,
        "routed_to_llm": routed,
        "routed_share": (routed / total) if total else 0.0,
    }


def _format_metrics(metrics: dict[str, Any]) -> str:
    lines = [
        f"reference_eval: {metrics['items']} items over {len(metrics['per_paper'])} fixture papers",
        f"  routed to the LLM check: {metrics['routed_to_llm']} "
        f"({metrics['routed_share']:.1%} of all items)",
        "  per paper (grobid/s2 items, dropped, routed):",
    ]
    for name, counts in metrics["per_paper"].items():
        lines.append(
            f"    {name}: {counts['grobid']} grobid + {counts['s2']} s2, "
            f"{counts['dropped']} dropped, {counts['routed_to_llm']} routed, {counts['kept']} kept"
        )
    return "\n".join(lines)


def routed_check_items(
    fixture: dict[str, Any],
) -> tuple[Plan, list[tuple[str, Any, CheckPayloads]]]:
    """The routed check items of one fixture paper, built by the **production** payload builders
    (:mod:`paperz.references.written`) exactly as the parse step / live sub-step build them: for
    every planned check a ``(item_key, plan_item, payloads)`` triple. The eval has no database,
    so S2-side candidates fall back to the S2 entry's own view (``stub_view=None``); on the
    live database the candidate is the linked stub's view."""
    doc = _parsed_document(fixture)
    plan = plan_reconciliation(_grobid_refs(fixture), _s2_refs(fixture))
    out: list[tuple[str, Any, CheckPayloads]] = []
    for grobid_item in plan.grobid:
        if grobid_item.check is not None:
            out.append(
                (f"grobid:{grobid_item.key}", grobid_item, grobid_check_payloads(plan, grobid_item))
            )
    for s2_item in plan.s2:
        if s2_item.check is not None:
            out.append(
                (
                    f"s2:{s2_item.index}",
                    s2_item,
                    s2_check_payloads(plan, doc, s2_item, stub_view=None),
                )
            )
    return plan, out


def _summary(view: dict[str, Any] | None) -> str:
    """One-line summary of a payload side for the eval output."""
    if not view:
        return "(none)"
    parts = []
    if view.get("title"):
        parts.append(f"title={view['title']!r}")
    if view.get("authors"):
        parts.append(f"authors={', '.join(view['authors'][:3])}")
    if view.get("year") is not None:
        parts.append(f"year={view['year']}")
    if view.get("venue"):
        parts.append(f"venue={view['venue']!r}")
    if view.get("url"):
        parts.append(f"url={view['url']}")
    if view.get("ids"):
        parts.append("ids=" + ",".join(f"{k}:{v}" for k, v in sorted(view["ids"].items())))
    if view.get("no_written_evidence"):
        parts.append("NO-WRITTEN-EVIDENCE")
    return " ".join(parts) if parts else "(empty)"


def wrong_link_payload_report(fixtures_dir: Path | None = None) -> dict[str, Any]:
    """Deterministic: for every ``wrong_link`` label, whether the production check payload
    of that item contains the label's ``same_as`` GROBID entry among its written references (or
    carries the explicit no-written-evidence marker when the label has no ``same_as``)."""
    fixtures = load_fixtures(fixtures_dir)
    rows: list[dict[str, Any]] = []
    for label in load_labels(fixtures_dir):
        if label["verdict"] != "wrong_link":
            continue
        paper, item = label["paper"], label["item"]
        fixture = fixtures[paper]
        _plan, routed = routed_check_items(fixture)
        payloads = next((p for key, _item, p in routed if key == item), None)
        assert payloads is not None, f"{paper} {item}: wrong_link not routed to a check"
        same_as = label.get("same_as")
        if same_as:
            contained = same_as in payloads.written_keys
            marker = False
        else:
            contained = False
            marker = bool(payloads.reference_json.get("no_written_evidence"))
        rows.append(
            {
                "paper": paper,
                "item": item,
                "kind": next((i.check.value for k, i, _p in routed if k == item), None),
                "same_as": same_as,
                "written_keys": payloads.written_keys,
                "reference": _summary(payloads.reference_json),
                "candidate": _summary(payloads.candidate_json),
                "ok": contained or marker,
                "mode": "contains-same_as"
                if contained
                else ("no-written-evidence" if marker else "MISSING"),
            }
        )
    return {"items": rows, "ok": all(r["ok"] for r in rows), "total": len(rows)}


def _format_wrong_link_report(report: dict[str, Any]) -> str:
    lines = [
        f"  wrong_link payload check (production builder): "
        f"{sum(1 for r in report['items'] if r['ok'])}/{report['total']} ok"
    ]
    for row in report["items"]:
        lines.append(
            f"    {row['paper']} {row['item']} {row['kind']}: {row['mode']} "
            f"(written {row['written_keys']}) | written: {row['reference']} | "
            f"candidate: {row['candidate']}"
        )
    return "\n".join(lines)


def keep_link_payload_report(fixtures_dir: Path | None = None) -> dict[str, Any]:
    """Deterministic: for every ``correct_link`` label routed as a **link_check** (the S2
    link must stay), the production check payload must NOT present the written entry as a strong
    title match of the candidate - an unrelated nearest entry (or the no-written-evidence
    marker) is fine, a strong match is not (that combination is what unlinks on a
    ``contradicting_written_entry`` basis)."""
    fixtures = load_fixtures(fixtures_dir)
    rows: list[dict[str, Any]] = []
    for label in load_labels(fixtures_dir):
        if label["verdict"] != "correct_link":
            continue
        paper, item = label["paper"], label["item"]
        fixture = fixtures[paper]
        _plan, routed = routed_check_items(fixture)
        entry = next((r for r in routed if r[0] == item), None)
        if entry is None:
            continue  # not routed to a check (decided deterministically)
        _key, plan_item, payloads = entry
        if plan_item.check is None or plan_item.check.value != "link_check":
            continue
        strong = bool(payloads.reference_json.get("strong_written_match")) and bool(
            payloads.reference_json.get("grobid_key")
        )
        no_evidence = bool(payloads.reference_json.get("no_written_evidence"))
        rows.append(
            {
                "paper": paper,
                "item": item,
                "written_keys": payloads.written_keys,
                "reference": _summary(payloads.reference_json),
                "candidate": _summary(payloads.candidate_json),
                "ok": not strong,
                "mode": "no-written-evidence"
                if no_evidence
                else ("nearest-only" if not strong else "STRONG-MATCH"),
            }
        )
    return {"items": rows, "ok": all(r["ok"] for r in rows), "total": len(rows)}


def _format_keep_link_report(report: dict[str, Any]) -> str:
    lines = [
        f"  correct_link link_check payloads (no strong written match presented): "
        f"{sum(1 for r in report['items'] if r['ok'])}/{report['total']} ok"
    ]
    for row in report["items"]:
        lines.append(
            f"    {row['paper']} {row['item']}: {row['mode']} (written {row['written_keys']}) | "
            f"written: {row['reference']} | candidate: {row['candidate']}"
        )
    return "\n".join(lines)


def _llm_eval(fixtures_dir: Path | None = None) -> int:
    """Send the routed items through the real ``check_references`` prompt and print, per
    labelled item, the written vs candidate summary, the expected vs actual verdict and the
    model's reason - then the accuracy per verdict. Needs the user's key and a database
    (settings, prompt repo) — never run in CI."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from paperz.contracts.domain import LlmTask
    from paperz.core.db import create_engine, create_sessionmaker
    from paperz.core.settings import get_settings
    from paperz.llm.client import build_llm_client
    from paperz.llm.defaults import ALL_DEFAULT_TEMPLATES_BY_TASK
    from paperz.llm.defaults.references import (
        CheckReferencesInput,
        CheckReferencesItem,
        render_check_references,
    )
    from paperz.llm.pg_repos import PgPromptRepo
    from paperz.references.checks import check_input_items
    from paperz.schemas.llm_outputs import output_model_for
    from paperz.schemas.llm_outputs_references import CheckReferencesOutput

    labels = {(label["paper"], label["item"]): label for label in load_labels(fixtures_dir)}
    template = ALL_DEFAULT_TEMPLATES_BY_TASK[LlmTask.CHECK_REFERENCES]
    output_model = output_model_for(LlmTask.CHECK_REFERENCES)

    def _items_from_payloads(
        routed: list[tuple[str, Any, CheckPayloads]],
    ) -> list[CheckReferencesItem]:
        """The typed LLM input items of the routed checks, via the same round-trip the sub-step
        uses (``check_input_items`` over payload rows) - payload dicts -> ``ReferenceView``."""

        class _Row:
            def __init__(self, item_key: str, payloads: CheckPayloads) -> None:
                self.item_key = item_key
                self.reference_json = payloads.reference_json
                self.candidate_json = payloads.candidate_json

        return check_input_items([_Row(item_id, payloads) for item_id, _i, payloads in routed])

    async def run_all() -> tuple[Counter[str], Counter[str], list[str]]:
        settings = get_settings()
        engine = create_engine(settings)
        sessionmaker: async_sessionmaker[AsyncSession] = create_sessionmaker(engine)
        detail_lines: list[str] = []
        try:
            client = build_llm_client(settings, sessionmaker)
            try:
                # prefer the active DB template when one exists (admin-editable), else the seed
                try:
                    template_used = await PgPromptRepo(sessionmaker).active(
                        LlmTask.CHECK_REFERENCES
                    )
                except LookupError:
                    template_used = template
                correct: Counter[str] = Counter()
                total: Counter[str] = Counter()
                for name, fixture in load_fixtures(fixtures_dir).items():
                    _plan, routed = routed_check_items(fixture)
                    if not routed:
                        continue
                    items = _items_from_payloads(routed)
                    answered: dict[str, Any] = {}
                    for start in range(0, len(items), CHECKS_PER_CALL):
                        chunk = items[start : start + CHECKS_PER_CALL]
                        inp = CheckReferencesInput(
                            paper_title=fixture["citing"].get("title") or name,
                            paper_year=fixture["citing"].get("year"),
                            items=tuple(chunk),
                        )
                        messages = render_check_references(template_used, inp)
                        messages[-1]["content"] += "\nItem ids: " + json.dumps(
                            [item.item_id for item in chunk]
                        )
                        result = await client.complete_structured(
                            task=LlmTask.CHECK_REFERENCES,
                            messages=messages,
                            output_model=output_model,
                            prompt_version=(
                                f"{LlmTask.CHECK_REFERENCES.value}@v{template_used.version}"
                            ),
                        )
                        output = cast(CheckReferencesOutput, result.output)
                        for answer in output.items:
                            answered.setdefault(answer.item_id, answer)
                    for item_id, plan_item, payloads in routed:
                        label = labels.get((name, item_id))
                        if label is None:
                            continue
                        expected = VERDICT_BY_LABEL[label["verdict"]]
                        got = answered.get(item_id)
                        total[expected] += 1
                        got_verdict = got.verdict.value if got is not None else None
                        if got_verdict == expected:
                            correct[expected] += 1
                        kind = plan_item.check.value if plan_item.check is not None else "?"
                        written = _summary(payloads.reference_json)
                        candidate = _summary(payloads.candidate_json)
                        mark = "OK" if got_verdict == expected else "WRONG"
                        reason = got.reason if got is not None else "(unanswered)"
                        basis = got.basis.value if got is not None else None
                        detail_lines.append(
                            f"  {name} {item_id} {kind} | written: {written}"
                            f" | candidate: {candidate} | "
                            f"expected {expected} got {got_verdict} {mark} | basis: {basis} | "
                            f"reason: {reason}"
                        )
            finally:
                close = getattr(client, "close", None)
                if close is not None:
                    await close()
        finally:
            await engine.dispose()
        return correct, total, detail_lines

    correct, total, detail_lines = asyncio.run(run_all())
    lines = ["reference_eval --llm: per-item verdicts (real prompt, production payloads)"]
    lines.extend(detail_lines)
    lines.append("  accuracy per expected verdict:")
    for verdict in sorted(total):
        t = total[verdict]
        c = correct.get(verdict, 0)
        lines.append(f"    {verdict}: {c}/{t} correct ({c / t:.0%})")
    all_total = sum(total.values())
    all_correct = sum(correct.values())
    lines.append(f"    overall: {all_correct}/{all_total} correct ({all_correct / all_total:.0%})")
    print("\n".join(lines))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "path",
        nargs="?",
        default=None,
        help="fixture set to run on (default: the private benchmark in "
        "tests/fixtures_private/reference_eval/; e.g. backend/tests/fixtures/reference_cases)",
    )
    parser.add_argument(
        "--llm",
        action="store_true",
        help="send the routed items through the real check_references prompt (needs the key)",
    )
    args = parser.parse_args(argv)
    fixtures_dir = Path(args.path) if args.path else None
    directory = _dir(fixtures_dir)
    if not (directory / "papers").is_dir():
        print(
            f"reference_eval: no fixture set at {directory} "
            "(the default set lives in tests/fixtures_private/, which the public export "
            "does not contain; pass a path, e.g. "
            "backend/tests/fixtures/reference_cases)"
        )
        return 2
    if args.llm:
        return _llm_eval(fixtures_dir)
    print(_format_metrics(triage_metrics(fixtures_dir)))
    print(_format_wrong_link_report(wrong_link_payload_report(fixtures_dir)))
    print(_format_keep_link_report(keep_link_payload_report(fixtures_dir)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
