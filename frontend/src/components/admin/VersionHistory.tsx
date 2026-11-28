/**
 * Version history with a simple line-diff view, shared by the taxonomy editors (paper types,
 * citation types) and the prompt editor (T25). `versions` are newest-first; selecting a version
 * diffs it against the next older one. Non-active versions get an "Activate" button wired to the
 * `POST .../activate` endpoint.
 */

import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { diffLines, hasChanges } from "@/components/admin/diff";
import { formatDateTime } from "@/components/admin/format";
import { cn } from "@/lib/utils";

export interface VersionEntry {
  version: number;
  active: boolean;
  createdAt: string;
  /** Full text representation of the version, diffed against the previous one. */
  text: string;
}

export function VersionHistory({
  versions,
  onActivate,
  activatePending = false,
}: {
  versions: VersionEntry[];
  onActivate?: (version: number) => void;
  activatePending?: boolean;
}) {
  const [selected, setSelected] = useState(0);
  // Newest first, whatever order the API returned.
  const sorted = [...versions].sort((a, b) => b.version - a.version);
  const index = Math.min(selected, Math.max(0, sorted.length - 1));
  const current = sorted[index];
  const previous = sorted[index + 1];
  const lines = current != null && previous != null ? diffLines(previous.text, current.text) : [];

  if (versions.length === 0) return null;

  return (
    <section aria-label="Version history" className="flex flex-col gap-3">
      <h3 className="text-sm font-semibold">Version history</h3>
      <ul className="flex flex-col gap-1">
        {sorted.map((entry, i) => (
          <li key={entry.version} className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setSelected(i)}
              aria-current={i === index}
              className={cn(
                "flex flex-1 items-center gap-2 rounded-md border px-2 py-1 text-left text-sm hover:bg-accent",
                i === index ? "border-foreground bg-accent" : "border-border",
              )}
            >
              <span className="font-mono">v{entry.version}</span>
              {entry.active && <Badge>active</Badge>}
              <span className="text-xs text-muted-foreground">{formatDateTime(entry.createdAt)}</span>
            </button>
            {!entry.active && onActivate && (
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={activatePending}
                onClick={() => onActivate(entry.version)}
              >
                Activate
              </Button>
            )}
          </li>
        ))}
      </ul>
      {current != null && previous != null ? (
        hasChanges(previous.text, current.text) ? (
          <div
            aria-label={`Diff of v${previous.version} to v${current.version}`}
            className="max-h-96 overflow-auto rounded-md border bg-muted/40 font-mono text-xs"
          >
            {lines.map((line, i) => (
              <div
                key={i}
                className={cn(
                  "whitespace-pre-wrap px-2 py-px",
                  line.kind === "add" && "bg-green-100 text-green-900 dark:bg-green-950 dark:text-green-100",
                  line.kind === "remove" && "bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-100",
                )}
              >
                <span aria-hidden>{line.kind === "add" ? "+" : line.kind === "remove" ? "−" : " "}</span>
                {line.text === "" ? " " : line.text}
              </div>
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">
            v{current.version} is identical to v{previous.version}.
          </p>
        )
      ) : (
        <p className="text-sm text-muted-foreground">Only one version exists — nothing to compare yet.</p>
      )}
    </section>
  );
}
