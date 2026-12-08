/**
 * A 7 px status dot. With a `label` it is an image with that accessible name (and tooltip);
 * without one it is decorative. `StaleDot` is the deck's single amber dot that marks an
 * out-of-date analysis output on the row it affects (A4).
 */

import { cn } from "@/lib/utils";

export type StatusTone = "amber" | "accent" | "danger" | "muted";

const TONE_CLASS: Record<StatusTone, string> = {
  amber: "text-amber",
  accent: "text-accent-text",
  danger: "text-danger",
  muted: "text-ink-3",
};

export interface StatusDotProps {
  tone?: StatusTone;
  /** Accessible name and tooltip; omit for a decorative dot. */
  label?: string;
  /** A ring instead of a filled dot (e.g. "not classified"). */
  hollow?: boolean;
  className?: string;
}

export function StatusDot({ tone = "muted", label, hollow = false, className }: StatusDotProps) {
  return (
    <span
      role={label === undefined ? undefined : "img"}
      aria-label={label}
      aria-hidden={label === undefined ? true : undefined}
      title={label}
      data-tone={tone}
      className={cn(
        "inline-block size-[7px] shrink-0 rounded-full",
        TONE_CLASS[tone],
        hollow ? "shadow-[inset_0_0_0_1.5px_currentColor]" : "bg-current",
        className,
      )}
    />
  );
}

export function StaleDot({ label = "Out of date", className }: { label?: string; className?: string }) {
  return <StatusDot tone="amber" label={label} className={className} />;
}
