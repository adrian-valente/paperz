/**
 * LABELS in the source list (A1, slide 02): one "Labels" disclosure group over the whole
 * vocabulary — the busiest labels with their counts, the rest one click away behind "Show N
 * more" — then "All labels" → `/labels`. Every label links to `/library?label_id=<id>`; a label
 * filter in the URL (or an open label page) opens the group and highlights its row. The group's
 * labels load when it opens (or when the URL filters on a label); its open state is remembered
 * per browser.
 *
 * A label's count is its library papers (`labels`); a label no library paper carries shows 0
 * (never hidden).
 */

import { Link } from "@tanstack/react-router";
import { ChevronRight, Hash, LayoutGrid } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";

import { useVocabulary, type LabelOut } from "@/components/labels/use-labels";
import { flipScopeOf, followingElements } from "@/components/primitives/dom";
import { useFlip } from "@/components/primitives/use-flip";
import { NavCountText, NavItem, type NavCount } from "@/components/layout/nav-item";
import { NAV_ROW_ACTIVE_CLASS, NAV_ROW_CLASS, NAV_SECTION_CLASS } from "@/components/layout/nav-styles";
import { rememberLabelsOpen, useRememberedLabelsOpen } from "@/components/layout/sidebar-state";
import type { LibraryCounts } from "@/lib/use-library-counts";
import { cn } from "@/lib/utils";

/** Labels shown before "Show N more" in the open group. */
const SIDEBAR_PREVIEW_LABELS = 5;

interface CountsState {
  counts: LibraryCounts | undefined;
  pending: boolean;
}

/** The label's library-paper count. */
function labelPaperCount({ counts, pending }: CountsState, labelId: string): NavCount {
  if (counts !== undefined) return counts.labels?.[labelId] ?? 0;
  return pending ? "loading" : null;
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
  const vocabulary = useVocabulary();
  const labels = useMemo(() => vocabulary.data?.items ?? [], [vocabulary.data?.items]);
  const totalLabels = vocabulary.data?.total ?? labels.length;
  const rememberedOpen = useRememberedLabelsOpen();
  const [showAll, setShowAll] = useState(false);
  const groupRef = useRef<HTMLDivElement>(null);
  const flip = useFlip();
  const listId = useId();
  const headingId = useId();

  const sorted = useMemo(() => {
    const items = [...labels];
    const countOf = (label: LabelOut) => counts.counts?.labels?.[label.id] ?? label.paper_count ?? 0;
    items.sort((a, b) => countOf(b) - countOf(a) || a.name.localeCompare(b.name));
    return items;
  }, [labels, counts.counts]);

  // A label filter in the URL (or an open label page) opens the group, so the label is visible.
  const holdsActive = activeLabelId !== null && labels.some((label) => label.id === activeLabelId);
  const open = rememberedOpen || holdsActive;

  const activeIndex = sorted.findIndex((label) => label.id === activeLabelId);
  const expanded = showAll || activeIndex >= SIDEBAR_PREVIEW_LABELS;
  const shown = expanded ? sorted : sorted.slice(0, SIDEBAR_PREVIEW_LABELS);
  const hidden = sorted.length - shown.length;

  const captureFollowing = () => {
    const group = groupRef.current;
    if (group !== null) {
      flip.capture(followingElements(group, flipScopeOf(group)), { duration: 180 });
    }
  };

  const toggle = () => {
    captureFollowing();
    rememberLabelsOpen(!open);
  };

  return (
    <div role="group" aria-labelledby={headingId} className="flex flex-col gap-0.5">
      <p id={headingId} className={NAV_SECTION_CLASS}>
        Labels
      </p>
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
          <Hash aria-hidden className="size-4 shrink-0 text-ink-2" strokeWidth={1.6} />
          <span className="min-w-0 truncate">Labels</span>
        </button>
        {open && (
          <ul
            id={listId}
            aria-label="Labels"
            className="flex flex-col gap-0.5 py-0.5 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-top-1 motion-safe:duration-(--duration-unfold)"
          >
            {vocabulary.isPending ? (
              [0, 1, 2].map((index) => (
                <li key={index} aria-hidden className="flex h-7 items-center gap-2.5 pr-2.5 pl-[34px]">
                  <span className="h-2.5 rounded-[4px] bg-surface-sunk" style={{ width: `${62 - index * 12}%` }} />
                </li>
              ))
            ) : vocabulary.isError ? (
              <li className="flex h-7 items-center pl-[34px] text-xs text-ink-2">Labels unavailable</li>
            ) : sorted.length === 0 ? (
              <li className="flex h-7 items-center pl-[34px] text-xs text-ink-2">No labels yet</li>
            ) : (
              <>
                {shown.map((label) => {
                  const active = label.id === activeLabelId;
                  const count = labelPaperCount(counts, label.id);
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
                            , {count} {count === 1 ? "paper" : "papers"}
                          </span>
                        )}
                      </Link>
                    </li>
                  );
                })}
                {(hidden > 0 || (showAll && sorted.length > SIDEBAR_PREVIEW_LABELS)) && (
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
      <NavItem
        to="/labels"
        icon={LayoutGrid}
        label="All labels"
        active={labelsPageActive}
        count={vocabulary.data !== undefined ? totalLabels : vocabulary.isPending ? "loading" : null}
        countUnit={["label", "labels"]}
        onNavigate={onNavigate}
      />
    </div>
  );
}
