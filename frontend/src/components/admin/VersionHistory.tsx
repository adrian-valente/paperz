/**
 * Version history with a line diff, shared by the taxonomy editors (paper types, citation types)
 * and the prompt editor (T25; sprint 5 restyle). `versions` are newest-first; selecting a version
 * diffs it against the next older one. Non-active versions get an "Activate" button wired to the
 * `POST .../activate` endpoint. A `caps`-labelled card under the editor: the versions as quiet
 * rows, then the diff on the sunken surface (added lines green, removed lines red, both marked).
 */

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { diffLines, hasChanges } from "@/components/admin/diff";
import { Tag } from "@/components/admin/editor-ui";
import { cn } from "@/lib/utils";

/** "27 Nov 2026, 11:30"; the raw value when unparseable. */
function formatSaved(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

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
  const added = lines.filter((line) => line.kind === "add").length;
  const removed = lines.filter((line) => line.kind === "remove").length;

  if (versions.length === 0) return null;

  return (
    <section aria-label="Version history" className="flex min-w-0 flex-col gap-2">
      <div className="flex min-h-5 items-center gap-3 px-4">
        <h3 className="caps">History</h3>
        <span className="ml-auto text-xs text-ink-2">
          {sorted.length} version{sorted.length === 1 ? "" : "s"}
        </span>
      </div>
      <div className="min-w-0 rounded-lg bg-surface shadow-sm">
        <ul className="flex flex-col p-1.5">
          {sorted.map((entry, i) => (
            <li key={entry.version} className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setSelected(i)}
                aria-current={i === index}
                className={cn(
                  "flex h-9 min-w-0 flex-1 items-center gap-2.5 rounded-sm px-2.5 text-left text-[0.8125rem] outline-none",
                  "transition-colors duration-(--duration-fast) focus-visible:ring-2 focus-visible:ring-ring/60",
                  i === index ? "bg-surface-2 text-ink" : "text-ink-2 hover:bg-ink/[0.035] hover:text-ink",
                )}
              >
                <span className="w-9 shrink-0 font-mono font-[560] text-ink">v{entry.version}</span>
                {entry.active && <Tag tone="accent">active</Tag>}
                <span className="truncate text-xs text-ink-2">{formatSaved(entry.createdAt)}</span>
              </button>
              {!entry.active && onActivate && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-7 text-[0.78125rem] text-accent-text hover:text-accent-text"
                  disabled={activatePending}
                  onClick={() => onActivate(entry.version)}
                >
                  Activate
                </Button>
              )}
            </li>
          ))}
        </ul>
        <div className="flex flex-col gap-2 border-t border-line px-4 pt-3 pb-4">
          {current != null && previous != null ? (
            hasChanges(previous.text, current.text) ? (
              <>
                <p className="flex items-center gap-2 text-xs text-ink-2">
                  Changes from v{previous.version} to v{current.version}
                  <span className="ml-auto font-mono tabular-nums">
                    <span className="text-accent-text">+{added}</span> <span className="text-danger">−{removed}</span>
                  </span>
                </p>
                <div
                  aria-label={`Diff of v${previous.version} to v${current.version}`}
                  className="max-h-96 overflow-auto rounded-sm bg-surface-2 py-1.5 font-mono text-[0.71875rem] leading-[18px]"
                >
                  {lines.map((line, i) => (
                    <div
                      key={i}
                      className={cn(
                        "grid grid-cols-[1.25rem_minmax(0,1fr)] pr-3 whitespace-pre-wrap",
                        line.kind === "add" && "bg-accent-soft text-accent-ink",
                        line.kind === "remove" && "bg-danger-soft text-danger",
                        line.kind === "same" && "text-ink-2",
                      )}
                    >
                      <span aria-hidden className="text-center select-none">
                        {line.kind === "add" ? "+" : line.kind === "remove" ? "−" : " "}
                      </span>
                      <span>{line.text === "" ? " " : line.text}</span>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <p className="text-[0.8125rem] text-ink-2">
                v{current.version} is identical to v{previous.version}.
              </p>
            )
          ) : (
            <p className="text-[0.8125rem] text-ink-2">Only one version exists: nothing to compare yet.</p>
          )}
        </div>
      </div>
    </section>
  );
}
