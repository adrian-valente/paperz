/**
 * Line-based diff view for review revisions. Uses the scaled `reviewDiff` (common prefix/suffix
 * stripped, LCS table capped, line-set fallback with a notice for oversized diffs), so a
 * full-rebuild page diffed in History cannot freeze the tab. `before` is the older text (the
 * revision), `after` the current page. Added lines sit on the soft green, removed ones on the
 * soft red and struck through; each also carries its +/− mark (colour is never the only signal).
 * Long runs of unchanged lines fold to "Show N unchanged lines" (two lines of context kept around
 * every change), so the changes of a long review are in view at once.
 */

import { useMemo, useState } from "react";

import { foldUnchanged, reviewDiff, type DiffLine } from "@/components/reviews/line-diff";
import { cn } from "@/lib/utils";

function LineRow({ line }: { line: DiffLine }) {
  return (
    <div
      className={cn(
        "px-3 whitespace-pre-wrap",
        line.kind === "add" && "bg-accent-soft text-accent-ink",
        line.kind === "remove" && "bg-danger-soft text-danger line-through decoration-1",
      )}
    >
      <span aria-hidden className="mr-2 inline-block w-2 select-none">
        {line.kind === "add" ? "+" : line.kind === "remove" ? "−" : " "}
      </span>
      {line.text === "" ? " " : line.text}
    </div>
  );
}

export function DiffView({ before, after }: { before: string; after: string }) {
  const { lines, simplified } = useMemo(() => reviewDiff(before, after), [before, after]);
  const rows = useMemo(() => foldUnchanged(lines), [lines]);
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(new Set());
  if (lines.length === 0) {
    return <p className="text-sm text-ink-2">Both texts are empty.</p>;
  }
  const added = lines.filter((line) => line.kind === "add").length;
  const removed = lines.filter((line) => line.kind === "remove").length;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs text-ink-2">
        {added + removed === 0 ? (
          "Same text as the current review."
        ) : (
          <>
            Current review against this revision: <span className="text-accent-text">{added} added</span>,{" "}
            <span className="text-danger">{removed} removed</span> line{added + removed === 1 ? "" : "s"}
          </>
        )}
      </p>
      {simplified && (
        <p role="status" className="text-xs text-ink-2">
          Large diff: showing a simplified line-set diff (exact line matching is skipped above
          2,000 × 2,000 changed lines).
        </p>
      )}
      <div
        aria-label="Diff"
        className="max-h-96 overflow-auto rounded-md bg-surface-2 py-1 font-mono text-xs leading-5 text-ink"
      >
        {rows.map((row, index) =>
          row.kind === "line" ? (
            <LineRow key={index} line={row.line} />
          ) : expanded.has(row.start) ? (
            row.lines.map((line, offset) => <LineRow key={`${index}-${offset}`} line={line} />)
          ) : (
            <button
              key={index}
              type="button"
              onClick={() => setExpanded((current) => new Set(current).add(row.start))}
              className="my-0.5 block w-full px-3 py-0.5 text-left font-sans text-[0.6875rem] font-[560] text-ink-2 outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-inset"
            >
              Show {row.lines.length} unchanged lines
            </button>
          ),
        )}
      </div>
    </div>
  );
}
