/**
 * LABELS in the source list (A1, slide 02): one disclosure group per active label pool, each
 * label with its count, linking to `/library?label_id=<id>`; then "All labels" → `/labels`. A
 * group's labels load when it opens (or when the URL filters on a label, to find and open its
 * pool); the busiest labels come first, the rest one click away. Open groups are remembered per
 * browser; the first pool starts open.
 *
 * Follow-up F1: a label's count follows its view — the seeds carrying it (`label_seeds`), what a
 * click on it lists by default; a label no seed carries shows 0 (never hidden). The busiest are
 * still ranked by all the library papers carrying them (`labels`).
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronRight, Hash, LayoutGrid, Tag } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";

import type { LabelListResponse, LabelOut, LabelPoolOut } from "@/components/papers/use-paper-labels";
import { useLabelPools } from "@/components/papers/use-paper-labels";
import { unwrap } from "@/components/papers/use-papers";
import { flipScopeOf, followingElements } from "@/components/primitives/dom";
import { useFlip } from "@/components/primitives/use-flip";
import { NavCountText, NavItem, type NavCount } from "@/components/layout/nav-item";
import { NAV_ROW_ACTIVE_CLASS, NAV_ROW_CLASS, NAV_SECTION_CLASS } from "@/components/layout/nav-styles";
import { rememberPoolOpen, useRememberedPools } from "@/components/layout/sidebar-state";
import { api } from "@/lib/api";
import { DURATION } from "@/lib/motion";
import { queryKeys } from "@/lib/query-keys";
import type { LibraryCounts } from "@/lib/use-library-counts";
import { cn } from "@/lib/utils";

/** Labels shown before "Show all" in an open pool. */
export const POOL_PREVIEW_LABELS = 5;

/** The sidebar's own cache entry (the other label hooks shape `labels.list` differently); under
 * `["labels"]`, so `label.created` events refresh it. */
function sidebarPoolLabelsKey(poolId: string) {
  return [...queryKeys.labels.all, "sidebar", poolId] as const;
}

function usePoolLabelList(poolId: string, enabled: boolean) {
  return useQuery({
    queryKey: sidebarPoolLabelsKey(poolId),
    queryFn: async (): Promise<LabelOut[]> => {
      const body = await unwrap<LabelListResponse>(
        api.GET("/api/v1/label-pools/{pool_id}/labels", { params: { path: { pool_id: poolId } } }),
      );
      return body.items.filter((label) => label.merged_into == null);
    },
    enabled,
    staleTime: 60_000,
  });
}

interface CountsState {
  counts: LibraryCounts | undefined;
  pending: boolean;
}

/** The label's seeds (its library view's default count). */
function labelSeedCount({ counts, pending }: CountsState, labelId: string): NavCount {
  if (counts !== undefined) return counts.label_seeds?.[labelId] ?? 0;
  return pending ? "loading" : null;
}

function PoolGroup({
  pool,
  defaultOpen,
  activeLabelId,
  counts,
  onNavigate,
}: {
  pool: LabelPoolOut;
  defaultOpen: boolean;
  activeLabelId: string | null;
  counts: CountsState;
  onNavigate?: () => void;
}) {
  const remembered = useRememberedPools();
  const rememberedOpen = remembered[pool.id];
  // A label filter in the URL loads every pool's labels once, to open the pool that holds it.
  const labels = usePoolLabelList(pool.id, rememberedOpen ?? (defaultOpen || activeLabelId !== null));
  const holdsActive = activeLabelId !== null && (labels.data ?? []).some((label) => label.id === activeLabelId);
  const open = rememberedOpen ?? (defaultOpen || holdsActive);
  const [showAll, setShowAll] = useState(false);
  const groupRef = useRef<HTMLDivElement>(null);
  const flip = useFlip();
  const listId = useId();

  const sorted = useMemo(() => {
    const items = [...(labels.data ?? [])];
    const countOf = (label: LabelOut) => counts.counts?.labels?.[label.id] ?? 0;
    items.sort((a, b) => countOf(b) - countOf(a) || a.name.localeCompare(b.name));
    return items;
  }, [labels.data, counts.counts]);

  const activeIndex = sorted.findIndex((label) => label.id === activeLabelId);
  const expanded = showAll || activeIndex >= POOL_PREVIEW_LABELS;
  const shown = expanded ? sorted : sorted.slice(0, POOL_PREVIEW_LABELS);
  const hidden = sorted.length - shown.length;
  const Icon = pool.auto_label ? Hash : Tag;

  const captureFollowing = () => {
    const group = groupRef.current;
    if (group !== null) {
      flip.capture(followingElements(group, flipScopeOf(group)), {
        duration: open ? DURATION.base : DURATION.unfold,
      });
    }
  };

  const toggle = () => {
    captureFollowing();
    rememberPoolOpen(pool.id, !open);
  };

  return (
    <div ref={groupRef}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={toggle}
        className={cn(NAV_ROW_CLASS, "w-full text-left")}
      >
        <ChevronRight
          aria-hidden
          className={cn(
            "-mr-1 -ml-0.5 size-3 shrink-0 text-ink-3 transition-transform duration-(--duration-base) ease-out",
            open && "rotate-90",
          )}
          strokeWidth={1.8}
        />
        <Icon aria-hidden className="size-4 shrink-0 text-ink-2" strokeWidth={1.6} />
        <span className="min-w-0 truncate">{pool.name}</span>
      </button>
      {open && (
        <ul
          id={listId}
          aria-label={`${pool.name} labels`}
          className="flex flex-col gap-0.5 py-0.5 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-top-1 motion-safe:duration-(--duration-unfold)"
        >
          {labels.isPending ? (
            [0, 1, 2].map((index) => (
              <li key={index} aria-hidden className="flex h-7 items-center gap-2.5 pr-2.5 pl-[34px]">
                <span className="h-2.5 rounded-[4px] bg-surface-sunk" style={{ width: `${62 - index * 12}%` }} />
              </li>
            ))
          ) : labels.isError ? (
            <li className="flex h-7 items-center pl-[34px] text-xs text-ink-2">Labels unavailable</li>
          ) : sorted.length === 0 ? (
            <li className="flex h-7 items-center pl-[34px] text-xs text-ink-2">No labels yet</li>
          ) : (
            <>
              {shown.map((label) => {
                const active = label.id === activeLabelId;
                const count = labelSeedCount(counts, label.id);
                return (
                  <li key={label.id}>
                    <Link
                      to="/library"
                      search={{ label_id: label.id }}
                      activeOptions={{ exact: true }}
                      aria-current={active ? "page" : undefined}
                      onClick={onNavigate}
                      className={cn(
                        NAV_ROW_CLASS,
                        "h-7 gap-2.5 pl-[34px] text-[0.8125rem]",
                        active && NAV_ROW_ACTIVE_CLASS,
                      )}
                    >
                      <span
                        aria-hidden
                        className={cn("size-1.5 shrink-0 rounded-full", active ? "bg-accent-text" : "bg-ink-3")}
                      />
                      <span className="min-w-0 truncate">{label.name}</span>
                      <NavCountText count={count} />
                      {typeof count === "number" && (
                        <span className="sr-only">
                          , {count} {count === 1 ? "seed" : "seeds"}
                        </span>
                      )}
                    </Link>
                  </li>
                );
              })}
              {(hidden > 0 || (showAll && sorted.length > POOL_PREVIEW_LABELS)) && (
                <li>
                  <button
                    type="button"
                    onClick={() => {
                      captureFollowing();
                      setShowAll((value) => !value);
                    }}
                    className={cn(NAV_ROW_CLASS, "h-7 w-full pl-[50px] text-left text-xs text-ink-2")}
                  >
                    {hidden > 0 ? `Show ${hidden} more` : "Show fewer"}
                  </button>
                </li>
              )}
            </>
          )}
        </ul>
      )}
    </div>
  );
}

export function SidebarLabels({
  activeLabelId,
  labelsPageActive,
  counts,
  onNavigate,
}: {
  activeLabelId: string | null;
  labelsPageActive: boolean;
  counts: CountsState;
  onNavigate?: () => void;
}) {
  const pools = useLabelPools();
  const activePools = (pools.data?.items ?? []).filter((pool) => pool.archived_at == null);
  const totalLabels = activePools.reduce((sum, pool) => sum + (pool.label_count ?? 0), 0);
  const headingId = useId();

  return (
    <div role="group" aria-labelledby={headingId} className="flex flex-col gap-0.5">
      <p id={headingId} className={NAV_SECTION_CLASS}>
        Labels
      </p>
      {pools.isPending &&
        [0, 1].map((index) => (
          <div key={index} aria-hidden className="flex h-[30px] items-center gap-2.5 px-2.5">
            <span className="size-4 rounded-[4px] bg-surface-sunk" />
            <span className="h-2.5 w-20 rounded-[4px] bg-surface-sunk" />
          </div>
        ))}
      {activePools.map((pool, index) => (
        <PoolGroup
          key={pool.id}
          pool={pool}
          defaultOpen={index === 0}
          activeLabelId={activeLabelId}
          counts={counts}
          onNavigate={onNavigate}
        />
      ))}
      <NavItem
        to="/labels"
        icon={LayoutGrid}
        label="All labels"
        active={labelsPageActive}
        count={pools.data !== undefined ? totalLabels : pools.isPending ? "loading" : null}
        countUnit={["label", "labels"]}
        onNavigate={onNavigate}
      />
    </div>
  );
}
