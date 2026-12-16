/**
 * The tool activity of one answer (sprint 7): one quiet line, collapsed by default
 * ("Searched your library · Read pp. 4–6 · 3 steps"); expanded, the list of the calls with their
 * label, summary and duration. While the answer streams, a running call shows its label with a
 * pulse. Both the stored `ToolActivityOut[]` and the live `LiveTool[]` normalize to `ActivityItem`.
 */

import { ChevronRight } from "lucide-react";
import { useState } from "react";

import type { LiveTool } from "@/lib/chat-stream";
import type { ToolActivityOut } from "@/components/chat/chat-api";
import { cn } from "@/lib/utils";

/** One tool call as the line shows it. */
export interface ActivityItem {
  label: string;
  summary: string | null;
  isError: boolean;
  durationMs: number | null;
  running: boolean;
}

export function toActivityItems(tools: readonly ToolActivityOut[]): ActivityItem[] {
  return tools.map((tool) => ({
    label: tool.label,
    summary: tool.summary,
    isError: tool.is_error,
    durationMs: tool.duration_ms,
    running: false,
  }));
}

export function liveToActivityItems(tools: readonly LiveTool[]): ActivityItem[] {
  return tools.map((tool) => ({
    label: tool.label,
    summary: tool.summary,
    isError: tool.isError,
    durationMs: tool.durationMs,
    running: tool.summary === null && !tool.isError,
  }));
}

/** The collapsed line: the first two labels, then the step count. */
export function collapsedActivityLine(items: readonly ActivityItem[]): string {
  if (items.length === 0) return "";
  const labels = items.slice(0, 2).map((item) => item.label);
  const rest = items.length > 2 ? ` · ${items.length} steps` : "";
  return `${labels.join(" · ")}${rest}`;
}

/** `12 ms`, `1.2 s`. */
function formatDuration(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export function ToolActivityLine({ items }: { items: readonly ActivityItem[] }) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  return (
    <div className="mt-2 text-xs text-ink-2">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="inline-flex max-w-full items-center gap-1 rounded-sm text-left outline-none transition-colors duration-(--duration-fast) hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <ChevronRight
          aria-hidden
          className={cn("size-3 shrink-0 transition-transform duration-(--duration-fast)", open && "rotate-90")}
        />
        <span className="truncate">{collapsedActivityLine(items)}</span>
      </button>
      {open && (
        <ul
          className="mt-1.5 flex flex-col gap-1 border-l border-line pl-3"
          data-testid="tool-activity-list"
        >
          {items.map((item, index) => (
            <li key={`${item.label}-${index}`} className="flex flex-wrap items-baseline gap-x-2">
              <span className={cn(item.isError && "text-danger")}>
                {item.label}
                {item.running && (
                  <span aria-hidden className="ml-1 inline-block size-1.5 animate-pulse rounded-full bg-ink-2" />
                )}
              </span>
              {item.summary !== null && <span className="text-ink-2">— {item.summary}</span>}
              {item.isError && <span className="text-danger">failed</span>}
              {item.durationMs !== null && !item.isError && <span className="text-ink-3">{formatDuration(item.durationMs)}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
