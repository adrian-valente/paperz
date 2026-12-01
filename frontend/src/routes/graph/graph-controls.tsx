/**
 * Toolbar of the graph view: scope (ego center + hops vs. whole library), the layout switch
 * (fcose / by year), the per-citation-type edge filters (which double as the edge legend), the
 * sprint-3 "highlight label" control (pool → label; highlighted nodes keep full opacity, the
 * others are dimmed — cleared here too) and the node-type legend (node colors; dashed =
 * needs PDF).
 */

import { Link } from "@tanstack/react-router";

import { GRAPH_LAYOUTS, type GraphLayoutName } from "@/graph/adapter";
import { DEFAULT_CITATION_TYPES, citationTypeColor, citationTypeLabel } from "@/graph/citation-type-colors";
import {
  UNCLASSIFIED_TOGGLE_COLOR,
  type EdgeTypeFilter,
  citationTypesInGraph,
  hasUnclassifiedEdges,
  toggleEdgeType,
} from "@/graph/mapping";
import { DEFAULT_PAPER_TYPES } from "@/graph/paper-type-colors";
import type { GraphEdge } from "@/graph/mapping";
import { LabelCombobox } from "@/components/papers/label-picker";
import { useLabelPools } from "@/components/papers/use-paper-labels";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";

function ToggleButton({
  pressed,
  color,
  label,
  onClick,
}: {
  pressed: boolean;
  color: string;
  label: string;
  onClick: () => void;
}) {
  return (
    <Button
      type="button"
      variant={pressed ? "secondary" : "outline"}
      size="xs"
      aria-pressed={pressed}
      onClick={onClick}
      className={cn(!pressed && "text-muted-foreground")}
    >
      <span
        aria-hidden
        className="size-2.5 rounded-full border border-black/20"
        style={{ backgroundColor: color, opacity: pressed ? 1 : 0.35 }}
      />
      {label}
    </Button>
  );
}

export function GraphControls({
  center,
  hops,
  layout,
  onLayoutChange,
  filter,
  onFilterChange,
  edges,
  highlightPoolId,
  highlightLabelId,
  onHighlightPoolChange,
  onHighlightLabelChange,
}: {
  /** Ego center paper id, or undefined for the library scope. */
  center?: string;
  hops: 1 | 2;
  layout: GraphLayoutName;
  onLayoutChange: (layout: GraphLayoutName) => void;
  filter: EdgeTypeFilter;
  onFilterChange: (filter: EdgeTypeFilter) => void;
  edges: readonly GraphEdge[];
  /** Sprint 3 (T36): the pool whose label is highlighted ("all" = no highlight). */
  highlightPoolId: string;
  /** The highlighted label id, or null. */
  highlightLabelId: string | null;
  onHighlightPoolChange: (poolId: string) => void;
  onHighlightLabelChange: (labelId: string | null) => void;
}) {
  // All seven default types first (stable order), then any extra keys present in the graph.
  const typeKeys = [
    ...DEFAULT_CITATION_TYPES.map((type) => type.key),
    ...citationTypesInGraph(edges).filter((key) => !DEFAULT_CITATION_TYPES.some((t) => t.key === key)),
  ];
  const poolsQuery = useLabelPools();
  const activePools = (poolsQuery.data?.items ?? []).filter((pool) => pool.archived_at == null);

  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <div className="flex items-center gap-1" role="group" aria-label="Scope and hops">
        {center != null ? (
          <>
            <span className="mr-1 text-xs text-muted-foreground">Centered on this paper, </span>
            {([1, 2] as const).map((value) => (
              <Button
                key={value}
                type="button"
                variant={hops === value ? "secondary" : "outline"}
                size="xs"
                aria-pressed={hops === value}
                asChild
              >
                <Link to="/graph" search={{ center, hops: value }}>
                  {value} hop{value > 1 ? "s" : ""}
                </Link>
              </Button>
            ))}
            <Button type="button" variant="ghost" size="xs" asChild>
              <Link to="/graph" search={{}}>Whole library</Link>
            </Button>
          </>
        ) : (
          <Button type="button" variant="secondary" size="xs" asChild>
            <Link to="/graph" search={{}}>Whole library</Link>
          </Button>
        )}
      </div>

      <div className="flex items-center gap-1" role="group" aria-label="Layout">
        {GRAPH_LAYOUTS.map((option) => (
          <Button
            key={option.name}
            type="button"
            variant={layout === option.name ? "secondary" : "outline"}
            size="xs"
            aria-pressed={layout === option.name}
            onClick={() => onLayoutChange(option.name)}
          >
            {option.label}
          </Button>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Edge type filters">
        <span className="mr-1 text-xs text-muted-foreground">Edges:</span>
        {typeKeys.map((key) => (
          <ToggleButton
            key={key}
            pressed={!filter.hiddenTypes.has(key)}
            color={citationTypeColor(key)}
            label={citationTypeLabel(key)}
            onClick={() => onFilterChange(toggleEdgeType(filter, key))}
          />
        ))}
        {hasUnclassifiedEdges(edges) && (
          <ToggleButton
            pressed={filter.showUnclassified}
            color={UNCLASSIFIED_TOGGLE_COLOR}
            label="Unclassified"
            onClick={() => onFilterChange({ ...filter, showUnclassified: !filter.showUnclassified })}
          />
        )}
      </div>

      <div className="flex items-center gap-1" role="group" aria-label="Highlight label">
        <span className="mr-1 text-xs text-muted-foreground">Highlight:</span>
        <Select
          value={highlightPoolId}
          onValueChange={(next) => onHighlightPoolChange(next)}
        >
          <SelectTrigger aria-label="Highlight pool" className="h-6 w-36 text-xs">
            <SelectValue placeholder="No highlight" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">No highlight</SelectItem>
            {activePools.map((pool) => (
              <SelectItem key={pool.id} value={pool.id}>
                {pool.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <LabelCombobox
          poolId={highlightPoolId === "all" ? null : highlightPoolId}
          value={highlightLabelId}
          onChange={onHighlightLabelChange}
          ariaLabel="Highlight label"
        />
        {highlightLabelId != null && (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            onClick={() => {
              onHighlightPoolChange("all");
              onHighlightLabelChange(null);
            }}
          >
            Clear
          </Button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1" aria-label="Node type legend">
        <span className="text-xs text-muted-foreground">Nodes:</span>
        {DEFAULT_PAPER_TYPES.map((type) => (
          <span key={type.key} className="flex items-center gap-1 text-xs text-muted-foreground">
            <span
              aria-hidden
              className="size-2.5 rounded-full border border-black/20"
              style={{ backgroundColor: type.color }}
            />
            {type.label}
          </span>
        ))}
        <span className="text-xs text-muted-foreground">dashed = needs PDF</span>
      </div>
    </div>
  );
}
