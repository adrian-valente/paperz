/**
 * The scope chip of a chat (sprint 7): which thing the conversation is about — one paper (its
 * title) or the whole library — shown in the panel's header and the conversation rows.
 */

import { BookOpen, Library } from "lucide-react";

import type { ChatScope } from "@/lib/chat-stream";
import { cn } from "@/lib/utils";

export function ScopeChip({
  scope,
  paperTitle,
  className,
}: {
  scope: ChatScope;
  /** The title of a `paper` scope's paper, when known. */
  paperTitle?: string | null;
  className?: string;
}) {
  if (scope === "paper") {
    return (
      <span
        className={cn(
          "inline-flex max-w-56 items-center gap-1.5 rounded-full border border-line bg-surface px-2.5 py-1 text-xs text-ink-2",
          className,
        )}
        data-testid="scope-chip"
        data-scope="paper"
        title={paperTitle ?? undefined}
      >
        <BookOpen aria-hidden className="size-3 shrink-0 text-accent-text" />
        <span className="truncate">{paperTitle ?? "This paper"}</span>
      </span>
    );
  }
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border border-line bg-surface px-2.5 py-1 text-xs text-ink-2",
        className,
      )}
      data-testid="scope-chip"
      data-scope="library"
    >
      <Library aria-hidden className="size-3 shrink-0 text-accent-text" />
      Library
    </span>
  );
}
