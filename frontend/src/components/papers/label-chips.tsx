/**
 * The compact label chips of a library row (`PaperListItem.labels`, T30 contract): pool-colored
 * badges (the color comes from the pool id, see `label-colors.ts`), truncated with a "+N" badge
 * past `max`. Used by the library table's Labels column. `priorityLabelId` (the library's active
 * label filter) is shown first, so the label a list is filtered by is never hidden behind "+N".
 */

import { poolColor } from "@/components/papers/label-colors";
import type { PaperLabelChip } from "@/components/papers/use-paper-labels";
import { Badge } from "@/components/ui/badge";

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
          ...chips.filter((chip) => chip.label_id === priorityLabelId),
          ...chips.filter((chip) => chip.label_id !== priorityLabelId),
        ];
  const shown = ordered.slice(0, max);
  const rest = chips.length - shown.length;
  if (chips.length === 0) return <span className="text-sm text-muted-foreground">—</span>;
  return (
    <div className="flex flex-wrap items-center gap-1" data-testid="label-chips">
      {shown.map((chip) => {
        const color = poolColor(chip.pool_id);
        return (
          <Badge
            key={chip.label_id}
            variant="outline"
            style={{ borderColor: color, color }}
            title={`${chip.name} (label)`}
          >
            <span className="size-2 rounded-full" style={{ backgroundColor: color }} aria-hidden />
            {chip.name}
          </Badge>
        );
      })}
      {rest > 0 && <Badge variant="secondary">+{rest}</Badge>}
    </div>
  );
}
