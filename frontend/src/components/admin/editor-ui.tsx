/**
 * Building blocks of the admin editors (taxonomy, prompts; sprint 5): the master list next to
 * the editor (a quiet source list, the selected item raised as in the sidebar), the editor card
 * with its header, `caps`-labelled groups that break long forms, fields with their error inline,
 * and the save bar.
 */

import { Check } from "lucide-react";
import type { ReactNode } from "react";

import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

export interface EditorListItem {
  id: string;
  title: ReactNode;
  /** Right-aligned quiet detail ("v2"). */
  meta?: ReactNode;
  /** A colour dot before the title (paper and citation types). */
  color?: string;
  mono?: boolean;
}

/** The master list: one button per item, `aria-current` on the selected one. */
export function EditorList({
  label,
  items,
  selectedId,
  onSelect,
}: {
  label: string;
  items: readonly EditorListItem[];
  selectedId: string | undefined;
  onSelect: (id: string) => void;
}) {
  return (
    <ul aria-label={label} className="grid grid-cols-2 gap-0.5 max-sm:grid-cols-1 lg:flex lg:flex-col">
      {items.map((item) => {
        const selected = item.id === selectedId;
        return (
          <li key={item.id} className="min-w-0">
            <button
              type="button"
              onClick={() => onSelect(item.id)}
              aria-current={selected}
              className={cn(
                "flex h-9 w-full min-w-0 items-center gap-2.5 rounded-sm px-2.5 text-left text-[0.84375rem] text-ink outline-none",
                "transition-colors duration-(--duration-fast) focus-visible:ring-2 focus-visible:ring-ring/60",
                selected ? "bg-surface font-[560] shadow-sm" : "hover:bg-ink/[0.045]",
              )}
            >
              {item.color !== undefined && (
                <span aria-hidden className="size-[7px] shrink-0 rounded-full" style={{ backgroundColor: item.color }} />
              )}
              <span className={cn("min-w-0 flex-1 truncate", item.mono && "font-mono text-[0.78125rem]")}>{item.title}</span>
              {item.meta != null && (
                <span className="shrink-0 text-[0.71875rem] font-normal text-ink-2 tabular-nums">{item.meta}</span>
              )}
            </button>
          </li>
        );
      })}
    </ul>
  );
}

/** The two-column layout of a master–detail editor; stacked under 1024 px. */
export function EditorLayout({ list, children }: { list: ReactNode; children: ReactNode }) {
  return (
    <div className="grid min-w-0 items-start gap-x-8 gap-y-5 lg:grid-cols-[14rem_minmax(0,1fr)]">
      <div className="min-w-0 lg:sticky lg:top-4">{list}</div>
      <div className="flex min-w-0 flex-col gap-7">{children}</div>
    </div>
  );
}

/** A small outlined tag ("v2", "active"). */
export function Tag({ children, tone = "quiet" }: { children: ReactNode; tone?: "quiet" | "accent" }) {
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-xs px-1.5 text-[0.6875rem] font-semibold whitespace-nowrap",
        tone === "accent"
          ? "bg-accent-soft text-accent-ink"
          : "text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)]",
      )}
    >
      {children}
    </span>
  );
}

/** The editor's card: a header (title, tags, one line) over groups separated by hairlines. */
export function EditorCard({
  title,
  tags,
  description,
  children,
}: {
  title: ReactNode;
  tags?: ReactNode;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="min-w-0 rounded-lg bg-surface shadow-sm [&>*+*]:border-t [&>*+*]:border-line">
      <div className="flex flex-col gap-1 px-5 pt-4 pb-4">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          <h2 className="min-w-0 text-[1.0625rem] font-semibold text-ink">{title}</h2>
          {tags}
        </div>
        {description != null && <p className="text-[0.8125rem] leading-[19px] text-ink-2">{description}</p>}
      </div>
      {children}
    </div>
  );
}

/** A `caps`-labelled group inside the editor card. */
export function EditorGroup({
  label,
  aside,
  children,
  className,
}: {
  label: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section aria-label={label} className={cn("flex flex-col gap-4 px-5 pt-4 pb-5", className)}>
      <div className="flex min-h-7 items-center gap-3">
        <h3 className="caps">{label}</h3>
        {aside != null && <div className="ml-auto">{aside}</div>}
      </div>
      {children}
    </section>
  );
}

/** A labelled field with its hint, or its error, inline under the control. */
export function EditorField({
  label,
  htmlFor,
  hint,
  error,
  errorId,
  children,
}: {
  label: string;
  htmlFor: string;
  hint?: ReactNode;
  error?: string | null;
  /** Put it on the control's `aria-describedby`. */
  errorId?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={htmlFor} className="text-[0.8125rem] font-[560] text-ink">
        {label}
      </Label>
      {children}
      {error != null ? (
        <p id={errorId} role="alert" className="text-[0.8125rem] leading-[18px] text-danger">
          {error}
        </p>
      ) : (
        hint != null && <p className="text-xs leading-4 text-ink-2">{hint}</p>
      )}
    </div>
  );
}

/** The bottom of the editor card: the save button and the save outcome. */
export function SaveBar({
  children,
  saved,
  error,
}: {
  children: ReactNode;
  /** Shown after a successful save. */
  saved?: ReactNode;
  error?: string | null;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-b-lg bg-surface-2/50 px-5 py-3.5">
      {children}
      {error != null ? (
        <p role="alert" className="min-w-0 flex-1 text-[0.8125rem] leading-[18px] text-danger">
          {error}
        </p>
      ) : (
        saved != null && (
          <p role="status" className="flex min-w-0 flex-1 items-center gap-1.5 text-[0.8125rem] leading-[18px] text-accent-text">
            <Check aria-hidden className="size-3.5 shrink-0" />
            {saved}
          </p>
        )
      )}
    </div>
  );
}
