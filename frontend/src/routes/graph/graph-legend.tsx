/**
 * The graph legend (slide 06, under "Legend" in the control capsule). The edge part is also the
 * edge filter (GR4): one row per citation type with its token colour, its count in the graph and
 * a switch; the unclassified edges get a row when the graph has any. The node part explains the
 * canvas: colour = paper type, size = cited in library, dashed = needs PDF.
 */

import { Switch } from "radix-ui";

import { DEFAULT_CITATION_TYPES, citationTypeLabel } from "@/graph/citation-type-colors";
import { citationTypeCssColor, paperTypeCssColor } from "@/graph/graph-palette";
import {
  citationTypesInGraph,
  hasUnclassifiedEdges,
  toggleEdgeType,
  type EdgeTypeFilter,
  type GraphEdge,
} from "@/graph/mapping";
import { shortPaperTypeLabel } from "@/components/primitives/paper-type-tokens";
import { DEFAULT_PAPER_TYPES } from "@/graph/paper-type-colors";
import { cn } from "@/lib/utils";

/** The node legend's order: two columns as on the slide. */
const NODE_TYPE_ORDER = ["method", "observation", "experiment", "review", "theory", "opinion", "proof"];

/** One citation type: its colour, name, count and switch. A type with no edge in the graph is
 * switched off and inert (slide 06: "Supports 0" off), so the legend says at once which types
 * are drawn; it turns on by itself when the graph gains such an edge. */
function LegendSwitch({
  label,
  count,
  color,
  checked,
  onCheckedChange,
}: {
  label: string;
  count: number;
  color: string;
  checked: boolean;
  onCheckedChange: () => void;
}) {
  const empty = count === 0;
  return (
    <div className="flex h-[29px] items-center gap-3 text-sm" title={empty ? `No “${label}” citation in this graph` : undefined}>
      <span aria-hidden className="h-[2.5px] w-3.5 shrink-0 rounded-full" style={{ backgroundColor: color }} />
      <span className={cn("min-w-0 flex-1 truncate", checked && !empty ? "text-ink" : "text-ink-2")}>{label}</span>
      <span className="w-6 text-right text-xs text-ink-2 tabular-nums">{count}</span>
      <Switch.Root
        checked={checked && !empty}
        disabled={empty}
        onCheckedChange={onCheckedChange}
        aria-label={label}
        className={cn(
          "relative inline-flex h-4 w-7 shrink-0 items-center rounded-full bg-surface-sunk outline-none transition-colors duration-(--duration-fast)",
          "focus-visible:ring-2 focus-visible:ring-ring/60 data-[state=checked]:bg-primary",
        )}
      >
        <Switch.Thumb
          className={cn(
            "block size-3 translate-x-0.5 rounded-full bg-ink-3 shadow-xs transition-transform duration-(--duration-fast)",
            "data-[state=checked]:translate-x-[14px] data-[state=checked]:bg-white",
          )}
        />
      </Switch.Root>
    </div>
  );
}

export function GraphLegendPanel({
  filter,
  onFilterChange,
  edges,
}: {
  filter: EdgeTypeFilter;
  onFilterChange: (filter: EdgeTypeFilter) => void;
  /** Every edge of the graph (unfiltered), for the counts. */
  edges: readonly GraphEdge[];
}) {
  const counts = new Map<string, number>();
  for (const edge of edges) for (const type of edge.types ?? []) counts.set(type, (counts.get(type) ?? 0) + 1);
  const unclassified = edges.filter((edge) => (edge.types ?? []).length === 0).length;
  // The seven default types first (stable order), then any extra key present in the graph.
  const typeKeys = [
    ...DEFAULT_CITATION_TYPES.map((type) => type.key),
    ...citationTypesInGraph(edges).filter((key) => !DEFAULT_CITATION_TYPES.some((type) => type.key === key)),
  ];
  const paperTypes = NODE_TYPE_ORDER.map((key) => DEFAULT_PAPER_TYPES.find((type) => type.key === key)).filter(
    (type) => type !== undefined,
  );

  return (
    <div className="flex w-[264px] flex-col">
      <div role="group" aria-label="Edge type filters" className="flex flex-col px-1">
        <p className="caps pt-1 pb-1.5">Edges · citation type</p>
        {typeKeys.map((key) => (
          <LegendSwitch
            key={key}
            label={citationTypeLabel(key)}
            count={counts.get(key) ?? 0}
            color={citationTypeCssColor(key)}
            checked={!filter.hiddenTypes.has(key)}
            onCheckedChange={() => onFilterChange(toggleEdgeType(filter, key))}
          />
        ))}
        {hasUnclassifiedEdges(edges) && (
          <LegendSwitch
            label="Unclassified"
            count={unclassified}
            color="var(--color-line-strong)"
            checked={filter.showUnclassified}
            onCheckedChange={() => onFilterChange({ ...filter, showUnclassified: !filter.showUnclassified })}
          />
        )}
      </div>
      <div className="mx-1 my-2 h-px bg-line" />
      <div aria-label="Node legend" role="group" className="flex flex-col gap-2 px-1 pb-1">
        <p className="caps">Nodes</p>
        <ul className="grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs text-ink-2">
          {paperTypes.map((type) => (
            <li key={type.key} className="flex items-center gap-1.5">
              <span aria-hidden className="size-[7px] rounded-full" style={{ backgroundColor: paperTypeCssColor(type.key) }} />
              {shortPaperTypeLabel(type.key)}
            </li>
          ))}
          <li className="flex items-center gap-1.5">
            <span aria-hidden className="size-[7px] rounded-full shadow-[inset_0_0_0_1.5px_var(--color-type-none)]" />
            Not classified
          </li>
        </ul>
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 pt-1 text-xs text-ink-2">
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="inline-flex items-center gap-0.5">
              <span className="size-[5px] rounded-full bg-ink-3" />
              <span className="size-[9px] rounded-full bg-ink-3" />
            </span>
            size = cited in library
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="size-[11px] rounded-full border-[1.5px] border-dashed border-ink-2" />
            needs PDF
          </span>
        </p>
      </div>
    </div>
  );
}
