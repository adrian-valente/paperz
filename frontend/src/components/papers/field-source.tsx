/**
 * Per-field source attribution (design §13.1, S2 API license §4): every metadata field can be
 * traced back to the source that supplied it via `papers.field_sources`, shown here as a small
 * hint next to the field. No S2 logos or marks are used, only the name "Semantic Scholar".
 */

import type { SourceName } from "@/components/papers/use-papers";
import { sourceLabel } from "@/components/papers/meta";

/**
 * Small hint shown next to a metadata field: which source supplied it. Renders nothing when the
 * field has no source recorded.
 */
export function FieldSourceHint({ source }: { source: SourceName | null | undefined }) {
  const label = sourceLabel(source);
  if (label === null) return null;
  return (
    <span
      title={`Source: ${label}`}
      className="inline-flex items-center rounded-full border border-border bg-muted/60 px-1.5 py-px text-[10px] font-normal text-muted-foreground"
    >
      {label}
    </span>
  );
}
