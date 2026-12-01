/**
 * Line-based diff view for review revisions. Uses the scaled `reviewDiff` (common prefix/suffix
 * stripped, LCS table capped, line-set fallback with a notice for oversized diffs), so a
 * full-rebuild page diffed in History cannot freeze the tab. `before` is the older text (the
 * revision), `after` the current page.
 */

import { reviewDiff } from "@/components/reviews/line-diff";
import { cn } from "@/lib/utils";

export function DiffView({ before, after }: { before: string; after: string }) {
  const { lines, simplified } = reviewDiff(before, after);
  if (lines.length === 0) {
    return <p className="text-sm text-muted-foreground">Both texts are empty.</p>;
  }
  return (
    <div className="flex flex-col gap-2">
      {simplified && (
        <p role="status" className="text-xs text-muted-foreground">
          Large diff: showing a simplified line-set diff (exact line matching is skipped above
          2,000 × 2,000 changed lines).
        </p>
      )}
      <div
        aria-label="Diff"
        className="max-h-96 overflow-auto rounded-md border border-border font-mono text-xs leading-5"
      >
        {lines.map((line, index) => (
          <div
            key={index}
            className={cn(
              "whitespace-pre-wrap px-2 py-0.5",
              line.kind === "add" && "bg-green-500/10 text-green-700 dark:text-green-400",
              line.kind === "remove" && "bg-red-500/10 text-red-700 line-through dark:text-red-400",
            )}
          >
            <span aria-hidden className="mr-2 select-none">
              {line.kind === "add" ? "+" : line.kind === "remove" ? "−" : " "}
            </span>
            {line.text === "" ? " " : line.text}
          </div>
        ))}
      </div>
    </div>
  );
}
