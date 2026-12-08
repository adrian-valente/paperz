/** A thin labelled progress bar (A10 `.rr-bar`); the fill moves with `transform: scaleX` only. */

import { cn } from "@/lib/utils";

export function ProgressBar({ value, label, className }: { value: number; label?: string; className?: string }) {
  const pct = Math.max(0, Math.min(100, Math.round(value)));
  return (
    <div
      className={cn("h-1 w-full overflow-hidden rounded-[2px] bg-surface-sunk", className)}
      role="progressbar"
      aria-label={label}
      aria-valuenow={pct}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div
        className="h-full origin-left rounded-[2px] bg-primary transition-transform duration-(--duration-unfold) ease-out"
        style={{ transform: `scaleX(${pct / 100})` }}
      />
    </div>
  );
}
