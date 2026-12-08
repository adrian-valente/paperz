/**
 * The control capsule of the graph (A9, slide 06): one floating pill over the canvas, the only
 * surface of the app with a (small) backdrop blur. From left to right:
 *
 * - ego scope: the centred paper (its name opens it in the sheet, × leaves the ego graph), then
 *   1 hop / 2 hops / Library (links: the scope lives in the URL); library scope: "Library";
 * - the layout: Force (fcose) / By year;
 * - Highlight: pool → label (sprint 3, T36): papers without the label are dimmed; Clear;
 * - Legend: the per-citation-type edge switches (the edge filter, GR4) and the node legend.
 *
 * On a narrow canvas the capsule wraps to a second row.
 */

import { Link } from "@tanstack/react-router";
import { ChevronDown, Layers, Tag, X } from "lucide-react";
import type { ReactNode } from "react";

import { SegmentedControl } from "@/components/primitives/segmented-control";
import { LabelCombobox } from "@/components/papers/label-picker";
import { useLabelPools, usePoolLabels } from "@/components/papers/use-paper-labels";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { GRAPH_LAYOUTS, type GraphLayoutName } from "@/graph/adapter";
import { paperTypeCssColor } from "@/graph/graph-palette";
import { shortTitle, type EdgeTypeFilter, type GraphEdge, type GraphNode } from "@/graph/mapping";
import { GraphLegendPanel } from "@/routes/graph/graph-legend";
import { cn } from "@/lib/utils";

/** A capsule button (Highlight, Legend); `on` while its popover is open or its filter active. */
const CAPSULE_BUTTON = cn(
  "inline-flex h-8 items-center gap-1.5 rounded-full px-3 text-[0.8125rem] whitespace-nowrap text-ink outline-none",
  "transition-colors duration-(--duration-fast) hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/60",
  "data-[state=open]:bg-surface-2 [&_svg]:size-3.5 [&_svg]:shrink-0 [&_svg]:text-ink-2",
);

/** The capsule's segment tracks are pills (the primitive's items are 6 px rounded). */
const PILL_SEGMENTS = "rounded-full [&>*]:h-7 [&>*]:rounded-full [&>*]:px-3";

const SCOPE_LINK = cn(
  "inline-flex h-7 items-center rounded-full px-3 text-[0.78125rem] whitespace-nowrap text-ink-2 outline-none",
  "transition-colors duration-(--duration-fast) hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60",
  "data-[active=true]:bg-surface data-[active=true]:font-[560] data-[active=true]:text-ink data-[active=true]:shadow-sm",
);

/** A hairline between groups; dropped when the capsule has to wrap (narrow canvas). */
function Divider() {
  return <span aria-hidden className="mx-0.5 h-5 w-px shrink-0 bg-line @max-[44rem]:hidden" />;
}

function ScopeLinks({ center, hops }: { center?: string; hops: 1 | 2 }) {
  return (
    <div role="group" aria-label="Scope and hops" className="inline-flex gap-0.5 rounded-full bg-surface-sunk p-0.5">
      {center != null ? (
        <>
          {([1, 2] as const).map((value) => (
            <Link
              key={value}
              to="/graph"
              search={{ center, hops: value }}
              aria-current={hops === value ? "true" : undefined}
              data-active={hops === value}
              className={SCOPE_LINK}
            >
              {value} hop{value > 1 ? "s" : ""}
            </Link>
          ))}
          <Link to="/graph" search={{}} aria-label="Whole library" className={SCOPE_LINK}>
            Library
          </Link>
        </>
      ) : (
        <Link to="/graph" search={{}} aria-label="Whole library" aria-current="true" data-active className={SCOPE_LINK}>
          Library
        </Link>
      )}
    </div>
  );
}

function CenterChip({ node, onSelect }: { node: GraphNode; onSelect: () => void }) {
  return (
    <span className="inline-flex h-8 max-w-[13rem] items-center rounded-full bg-surface-2 pr-1 pl-3 text-[0.8125rem] text-ink">
      <button
        type="button"
        onClick={onSelect}
        title={node.title ?? undefined}
        aria-label={`Centred on ${node.title ?? "(untitled)"}`}
        className="inline-flex min-w-0 items-center gap-1.5 rounded-full font-[560] outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
      >
        <span
          aria-hidden
          className="size-[9px] shrink-0 rounded-full"
          style={{ backgroundColor: paperTypeCssColor(node.primary_type?.key) }}
        />
        <span className="truncate">{shortTitle(node.title)}</span>
      </button>
      <Link
        to="/graph"
        search={{}}
        aria-label="Leave the ego graph"
        className="ml-1 grid size-6 shrink-0 place-items-center rounded-full text-ink-2 outline-none hover:bg-surface hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-3"
      >
        <X aria-hidden strokeWidth={2.25} />
      </Link>
    </span>
  );
}

function HighlightPanel({
  poolId,
  labelId,
  onPoolChange,
  onLabelChange,
}: {
  poolId: string;
  labelId: string | null;
  onPoolChange: (poolId: string) => void;
  onLabelChange: (labelId: string | null) => void;
}) {
  const poolsQuery = useLabelPools();
  const activePools = (poolsQuery.data?.items ?? []).filter((pool) => pool.archived_at == null);
  return (
    <div role="group" aria-label="Highlight label" className="flex w-64 flex-col gap-2.5 p-1">
      <p className="caps">Highlight a label</p>
      <div className="flex items-center gap-2">
        <Select value={poolId} onValueChange={onPoolChange}>
          <SelectTrigger aria-label="Highlight pool" className="h-8 w-32 text-xs">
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
          poolId={poolId === "all" ? null : poolId}
          value={labelId}
          onChange={onLabelChange}
          ariaLabel="Highlight label"
        />
      </div>
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs text-ink-2">Papers without the label are dimmed.</p>
        {labelId != null && (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            onClick={() => {
              onPoolChange("all");
              onLabelChange(null);
            }}
          >
            Clear
          </Button>
        )}
      </div>
    </div>
  );
}

function CapsulePopover({
  trigger,
  label,
  active = false,
  children,
}: {
  trigger: ReactNode;
  /** Accessible name of the trigger. */
  label: string;
  active?: boolean;
  children: ReactNode;
}) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" aria-label={label} className={cn(CAPSULE_BUTTON, active && "bg-accent-soft text-accent-ink [&_svg]:text-accent-ink")}>
          {trigger}
          <ChevronDown aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        sideOffset={8}
        // Keeps the panel off the window's edges in a narrow window.
        collisionPadding={12}
        className="w-auto rounded-xl border-0 p-3 shadow-lg"
      >
        {children}
      </PopoverContent>
    </Popover>
  );
}

export function GraphControls({
  center,
  centerNode,
  onSelectCenter,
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
  className,
}: {
  /** Ego center paper id, or undefined for the library scope. */
  center?: string;
  /** The centre's node once the graph is loaded (its name and type in the chip). */
  centerNode?: GraphNode | null;
  /** Opens the centre in the sheet. */
  onSelectCenter: () => void;
  hops: 1 | 2;
  layout: GraphLayoutName;
  onLayoutChange: (layout: GraphLayoutName) => void;
  filter: EdgeTypeFilter;
  onFilterChange: (filter: EdgeTypeFilter) => void;
  /** Every edge of the graph (unfiltered), for the legend's counts. */
  edges: readonly GraphEdge[];
  /** Sprint 3 (T36): the pool whose label is highlighted ("all" = no highlight). */
  highlightPoolId: string;
  /** The highlighted label id, or null. */
  highlightLabelId: string | null;
  onHighlightPoolChange: (poolId: string) => void;
  onHighlightLabelChange: (labelId: string | null) => void;
  className?: string;
}) {
  // Types switched off by the user; a type without edges here is off without hiding anything.
  const typesInGraph = new Set(edges.flatMap((edge) => edge.types ?? []));
  const hiddenCount =
    [...filter.hiddenTypes].filter((type) => typesInGraph.has(type)).length + (filter.showUnclassified ? 0 : 1);
  const poolLabels = usePoolLabels(highlightPoolId === "all" ? null : highlightPoolId);
  const highlightName = poolLabels.data?.items.find((label) => label.id === highlightLabelId)?.name ?? null;

  return (
    <div
      role="group"
      aria-label="Graph controls"
      className={cn(
        "flex max-w-[calc(100%-2rem)] flex-wrap items-center gap-1.5 rounded-[22px] p-1.5 text-[0.8125rem]",
        // The only blurred surface of the app (slide 06): small, over the canvas only.
        "bg-surface/90 shadow-md backdrop-blur-md",
        className,
      )}
    >
      {center != null && centerNode != null && <CenterChip node={centerNode} onSelect={onSelectCenter} />}
      <ScopeLinks center={center} hops={hops} />
      <Divider />
      <SegmentedControl
        aria-label="Layout"
        value={layout}
        onValueChange={onLayoutChange}
        options={GRAPH_LAYOUTS.map((option) => ({ value: option.name, label: option.label }))}
        className={PILL_SEGMENTS}
      />
      <Divider />
      <CapsulePopover
        label={highlightLabelId != null ? `Highlight: ${highlightName ?? "a label"}` : "Highlight"}
        active={highlightLabelId != null}
        trigger={
          <>
            <Tag aria-hidden />
            <span className="max-w-[9rem] truncate">{highlightLabelId != null ? (highlightName ?? "Highlight") : "Highlight"}</span>
          </>
        }
      >
        <HighlightPanel
          poolId={highlightPoolId}
          labelId={highlightLabelId}
          onPoolChange={onHighlightPoolChange}
          onLabelChange={onHighlightLabelChange}
        />
      </CapsulePopover>
      <CapsulePopover
        label={hiddenCount > 0 ? `Legend, ${hiddenCount} edge ${hiddenCount === 1 ? "type" : "types"} hidden` : "Legend"}
        trigger={
          <>
            <Layers aria-hidden />
            Legend
            {hiddenCount > 0 && <span className="text-xs text-ink-2 tabular-nums">· {hiddenCount} hidden</span>}
          </>
        }
      >
        <GraphLegendPanel filter={filter} onFilterChange={onFilterChange} edges={edges} />
      </CapsulePopover>
    </div>
  );
}
