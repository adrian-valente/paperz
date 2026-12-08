/**
 * Per-field source attribution (design §13.1, S2 API license §4): every metadata field can be
 * traced back to the source that supplied it via `papers.field_sources`, shown in the Details row
 * of the paper page next to the field. No S2 logos or marks are used, only the name "Semantic
 * Scholar".
 */

import type { SourceName } from "@/components/papers/use-papers";
import { sourceLabel } from "@/components/papers/meta";

/** The quiet source name next to a metadata field; nothing when the field has no source. */
export function FieldSourceHint({ source }: { source: SourceName | null | undefined }) {
  const label = sourceLabel(source);
  if (label === null) return null;
  return (
    <span title={`Source: ${label}`} className="text-xs whitespace-nowrap text-ink-2">
      {label}
    </span>
  );
}
