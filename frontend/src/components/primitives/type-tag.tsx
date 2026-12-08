/**
 * The paper-type tag of the deck (slides 02, 03): a dot in the type's muted colour, always with
 * its word (colour is never the only signal), and the amber stale dot when an analysis output of
 * the paper is out of date. No type yet: a hollow dot and "Not classified".
 */

import { StaleDot } from "@/components/primitives/status-dot";
import { paperTypeTokenColor, shortPaperTypeLabel } from "@/components/primitives/paper-type-tokens";
import { paperTypeLabel } from "@/components/papers/paper-type-colors";
import { cn } from "@/lib/utils";

export interface TypeTagProps {
  /** The effective primary type (`TypeRef`), or nothing while unclassified. */
  type: { key: string; name?: string | null } | null | undefined;
  /** The full API name ("Method / tool / algorithm") instead of the short word. */
  full?: boolean;
  /** Adds the amber stale dot after the word. */
  stale?: boolean;
  staleLabel?: string;
  className?: string;
}

export function TypeTag({ type, full = false, stale = false, staleLabel, className }: TypeTagProps) {
  const label =
    type == null
      ? "Not classified"
      : full
        ? paperTypeLabel(type.key, type.name)
        : shortPaperTypeLabel(type.key, type.name);
  return (
    <span
      className={cn("inline-flex items-center gap-1.5 text-xs whitespace-nowrap text-ink-2", className)}
      data-type-key={type?.key ?? "none"}
    >
      <span
        aria-hidden
        data-slot="type-dot"
        className="inline-block size-[7px] shrink-0 rounded-full"
        style={
          type == null
            ? { boxShadow: "inset 0 0 0 1.5px var(--color-type-none)" }
            : { backgroundColor: paperTypeTokenColor(type.key) }
        }
      />
      {label}
      {stale && <StaleDot label={staleLabel ?? "An analysis output is out of date"} />}
    </span>
  );
}
