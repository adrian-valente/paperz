/**
 * The compact label chips of a paper (`PaperListItem.labels`): quiet neutral tags (sunken
 * surface, muted ink, 5 px radius, one neutral dot) truncated with a "+N" tag past `max`.
 * `priorityLabelId` (an active label filter) is shown first, so the label a list is filtered by
 * is never hidden behind "+N". Rendered by the component gallery (`scripts/shots/gallery`); the
 * library row draws its own inline variant (`MetaLabels` in `routes/library/paper-row.tsx`).
 */

import type { PaperLabelChip } from "@/components/papers/use-paper-labels";

const CHIP =
  "inline-flex h-5 max-w-48 items-center gap-1.5 rounded-xs bg-surface-2 px-1.5 text-xs whitespace-nowrap text-ink-2";

export function LabelChips({
  chips,
  max = 3,
  priorityLabelId,
}: {
  chips: readonly PaperLabelChip[];
  max?: number;
  priorityLabelId?: string;
}) {
  const ordered =
    priorityLabelId === undefined
      ? chips
      : [
          ...chips.filter((chip) => chip.id === priorityLabelId),
          ...chips.filter((chip) => chip.id !== priorityLabelId),
        ];
  const shown = ordered.slice(0, max);
  const rest = chips.length - shown.length;
  if (chips.length === 0) return <span className="text-sm text-ink-2">—</span>;
  return (
    <div className="flex flex-wrap items-center gap-1" data-testid="label-chips">
      {shown.map((chip) => (
        <span key={chip.id} className={CHIP} title={`${chip.name} (label)`}>
          <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-ink-3" />
          <span className="truncate">{chip.name}</span>
        </span>
      ))}
      {rest > 0 && (
        <span className={CHIP} title={`${rest} more label${rest === 1 ? "" : "s"}`}>
          +{rest}
        </span>
      )}
    </div>
  );
}
