/**
 * One row of the A5 reading list (slides 02, 03, 13): a serif title on one line and one meta
 * line (seed sprout, three authors + "+N", venue, year, labels), with only the exceptions on the
 * right — a live step with a small ring, "Needs PDF", "Failed" — then the type tag with its
 * amber stale dot. A ready paper with a PDF shows nothing but its type. Read and Graph appear on
 * hover or keyboard focus, over the right of the row (nothing moves). The title is a stretched
 * link: the whole row opens the paper (and keeps middle-click / ⌘-click).
 *
 * The row content fills the fixed-height wrapper that `ReadingList` positions; the wrapper is
 * the `group/row`, the roving tab stop and the stacking context.
 */

import { Link } from "@tanstack/react-router";
import { BookOpen, Sprout, Waypoints } from "lucide-react";
import { Fragment, type ReactNode } from "react";

import { poolColor } from "@/components/papers/label-colors";
import {
  isAnalysisStale,
  useCachedPaperDetail,
  type PaperListItem,
} from "@/components/papers/use-papers";
import { TypeTag } from "@/components/primitives/type-tag";
import {
  authorsLine,
  hasPdf,
  LABELS_SHOWN,
  rowException,
  rowMetaId,
  rowTitleId,
  type ExceptionTone,
  type RowException,
} from "@/routes/library/reading-row-model";
import { useLiveSubstep } from "@/routes/library/use-live-substeps";
import { cn } from "@/lib/utils";

/** A 12 px progress ring: turns while a step runs (transform only), still under reduced motion. */
export function LiveRing({ className, still = false }: { className?: string; still?: boolean }) {
  return (
    <svg
      viewBox="0 0 12 12"
      aria-hidden
      className={cn(
        "size-3 shrink-0",
        !still && "motion-safe:animate-[spin_1.4s_linear_infinite]",
        className,
      )}
    >
      <circle cx="6" cy="6" r="4.75" fill="none" stroke="currentColor" strokeOpacity="0.22" strokeWidth="1.5" />
      {!still && (
        <circle
          cx="6"
          cy="6"
          r="4.75"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeDasharray="16.4 29.8"
          transform="rotate(-90 6 6)"
        />
      )}
    </svg>
  );
}

const TONE_CLASS: Record<ExceptionTone, string> = {
  live: "text-accent-text",
  waiting: "text-ink-2",
  amber: "text-amber-ink",
  danger: "text-danger",
  muted: "text-ink-2",
};

export function RowExceptionTag({ exception }: { exception: RowException }) {
  return (
    <span
      className={cn("inline-flex items-center gap-[5px] text-xs whitespace-nowrap", TONE_CLASS[exception.tone])}
      data-exception={exception.tone}
    >
      {exception.tone === "live" && <LiveRing />}
      {exception.tone === "waiting" && <LiveRing still />}
      {exception.tone === "amber" && <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-amber" />}
      {exception.text}
    </span>
  );
}

/** The live exception of a listed paper (reads the streamed sub-step while it is analyzing). */
export function PaperRowException({
  item,
  hide,
}: {
  item: PaperListItem;
  /** An exception the surrounding view already states (Needs PDF on the Needs PDF page). */
  hide?: (exception: RowException) => boolean;
}) {
  const substep = useLiveSubstep(item.id);
  const exception = rowException(item, item.status === "analyzing" ? substep : null);
  if (exception === null || hide?.(exception) === true) return null;
  return <RowExceptionTag exception={exception} />;
}

/** The type tag with the stale dot when the paper's detail, if already cached, marks an output
 * out of date (list rows carry no staleness; no detail is fetched per row). */
export function PaperTypeCell({ item }: { item: PaperListItem }) {
  const detail = useCachedPaperDetail(item.id);
  return (
    <span className="flex w-[104px] shrink-0 justify-end">
      <TypeTag type={item.primary_type} stale={isAnalysisStale(detail.data)} />
    </span>
  );
}

function Sep() {
  return (
    <span aria-hidden className="px-[5px] text-ink-3">
      ·
    </span>
  );
}

/** The labels of the meta line: pool-coloured dots and names, the filtered label first and bold. */
export function MetaLabels({
  item,
  priorityLabelId,
}: {
  item: PaperListItem;
  priorityLabelId?: string;
}) {
  const chips = item.labels ?? [];
  if (chips.length === 0) return null;
  const ordered =
    priorityLabelId === undefined
      ? chips
      : [
          ...chips.filter((chip) => chip.label_id === priorityLabelId),
          ...chips.filter((chip) => chip.label_id !== priorityLabelId),
        ];
  const shown = ordered.slice(0, LABELS_SHOWN);
  const rest = chips.length - shown.length;
  return (
    <span data-testid="label-chips" title={chips.map((chip) => chip.name).join(", ")}>
      {shown.map((chip, index) => (
        <Fragment key={chip.label_id}>
          {index > 0 && " "}
          <span className="whitespace-nowrap">
            <span
              aria-hidden
              className="mr-[5px] inline-block size-[5px] translate-y-[-1.5px] rounded-full"
              style={{ backgroundColor: poolColor(chip.pool_id) }}
            />
            <span className={cn(chip.label_id === priorityLabelId && "font-semibold text-ink")}>
              {chip.name}
            </span>
          </span>
          {index < shown.length - 1 && <span aria-hidden>,</span>}
        </Fragment>
      ))}
      {rest > 0 && <span className="ml-1.5">+{rest}</span>}
    </span>
  );
}

export interface PaperRowProps {
  item: PaperListItem;
  /** Extra meta segments after the year (Needs PDF: cited by, last searched). */
  metaExtra?: ReactNode[];
  /** Replaces the whole meta line (an upload in progress, its result). */
  metaOverride?: ReactNode;
  showVenue?: boolean;
  showLabels?: boolean;
  /** The sprout "Seed" mark on seeds; off in a seeds-only list, where it is not an exception. */
  showSeedMark?: boolean;
  priorityLabelId?: string;
  /** The right cluster: the exception and the type tag, or a view's own actions. */
  trailing: ReactNode;
  /** Read and Graph on hover / keyboard focus (the library); off when `trailing` has actions. */
  hoverActions?: boolean;
  /** Whether this row is the list's tab stop: its inner actions are tabbable only then. */
  tabbable: boolean;
}

const ROW_ACTION =
  "inline-flex h-7 items-center gap-1.5 rounded-sm bg-surface px-2.5 text-[12.5px] font-[560] whitespace-nowrap text-ink shadow-sm outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-3.5 [&_svg]:text-ink-2";

export function PaperRow({
  item,
  metaExtra = [],
  metaOverride,
  showVenue = true,
  showLabels = true,
  showSeedMark = true,
  priorityLabelId,
  trailing,
  hoverActions = false,
  tabbable,
}: PaperRowProps) {
  const title = item.title?.trim() || null;
  const authors = authorsLine(item.authors);
  const segments: ReactNode[] = [];
  if (authors !== "") segments.push(<span key="authors">{authors}</span>);
  if (showVenue && item.venue) segments.push(<span key="venue">{item.venue}</span>);
  if (item.year != null) segments.push(<span key="year">{item.year}</span>);
  segments.push(...metaExtra);
  const labels = showLabels && (item.labels ?? []).length > 0;

  return (
    <div className="grid h-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-6 border-b border-line px-1">
      {/* Hover: a raised surface; keyboard selection: the soft green (slide 03). */}
      <div
        aria-hidden
        className="pointer-events-none absolute top-0 -bottom-px -inset-x-2 -z-10 rounded-md bg-surface opacity-0 shadow-sm transition-opacity duration-(--duration-fast) group-hover/row:opacity-100 group-has-[:focus-visible]/row:bg-accent-soft group-has-[:focus-visible]/row:opacity-100 group-has-[:focus-visible]/row:shadow-none group-focus-visible/row:bg-accent-soft group-focus-visible/row:opacity-100 group-focus-visible/row:shadow-none"
      />
      <div className="min-w-0">
        <Link
          to="/papers/$paperId"
          params={{ paperId: item.id }}
          id={rowTitleId(item.id)}
          tabIndex={-1}
          className={cn(
            "block truncate font-serif text-[16.5px] leading-[22px] font-medium text-ink outline-none after:absolute after:inset-0 after:content-['']",
            title === null && "text-ink-2 italic",
          )}
        >
          {title ?? "Untitled paper"}
        </Link>
        <div id={rowMetaId(item.id)} className="mt-0.5 truncate text-[12.5px] leading-[17px] text-ink-2">
          {metaOverride ?? (
            <>
              {item.is_seed && showSeedMark && (
                <>
                  <span className="inline-flex items-center gap-1 align-[-1px] text-accent-text">
                    <Sprout aria-hidden className="size-3" />
                    Seed
                  </span>
                  <Sep />
                </>
              )}
              {segments.map((segment, index) => (
                <Fragment key={index}>
                  {index > 0 && <Sep />}
                  {segment}
                </Fragment>
              ))}
              {labels && (
                <>
                  {segments.length > 0 && <Sep />}
                  <MetaLabels item={item} priorityLabelId={priorityLabelId} />
                </>
              )}
            </>
          )}
        </div>
      </div>
      <div className="relative z-10 flex items-center justify-end gap-2.5">{trailing}</div>
      {hoverActions && (
        <div className="pointer-events-none absolute inset-y-px right-[122px] z-10 flex items-center gap-2 bg-surface pl-2 opacity-0 transition-opacity duration-(--duration-fast) group-focus-within/row:pointer-events-auto group-focus-within/row:opacity-100 group-hover/row:pointer-events-auto group-hover/row:opacity-100 group-has-[:focus-visible]/row:bg-accent-soft group-focus-visible/row:bg-accent-soft before:absolute before:inset-y-0 before:right-full before:w-8 before:bg-linear-to-r before:from-transparent before:to-surface group-has-[:focus-visible]/row:before:to-accent-soft group-focus-visible/row:before:to-accent-soft">
          {hasPdf(item) && (
            <Link
              to="/papers/$paperId/read"
              params={{ paperId: item.id }}
              tabIndex={tabbable ? 0 : -1}
              aria-label={`Read ${title ?? "this paper"}`}
              className={ROW_ACTION}
            >
              <BookOpen aria-hidden />
              Read
            </Link>
          )}
          <Link
            to="/graph"
            search={{ center: item.id, hops: 1 }}
            tabIndex={tabbable ? 0 : -1}
            aria-label={`Graph of ${title ?? "this paper"}`}
            className={ROW_ACTION}
          >
            <Waypoints aria-hidden />
            Graph
          </Link>
        </div>
      )}
    </div>
  );
}
