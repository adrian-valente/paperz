/**
 * One label in the labels overview (slide 09, the "All labels" panel): its pool's colour dot, its
 * name and aliases, its paper count, the state of its review in one quiet word — "Review · 3
 * days ago" (an amber dot when papers arrived since, or the label needs a full rebuild), "No
 * review", "Rebuilding…", "Build failed" — and who created it (LLM / you). The whole row opens
 * the label's page; the description is its tooltip.
 *
 * The review state loads once the row comes near the screen (the API has no per-label review
 * summary on the label list): a quiet bar holds its place meanwhile, so nothing shifts.
 */

import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";

import { TAG } from "@/components/labels/label-ui";
import type { LabelOut } from "@/components/labels/use-labels";
import { poolColor } from "@/components/papers/label-colors";
import { StaleDot } from "@/components/primitives/status-dot";
import { isBuildActive } from "@/components/reviews/review-build-store";
import { formatAgo } from "@/components/reviews/review-time";
import { useLabelReviewBuild, useReviewPage } from "@/components/reviews/use-reviews";
import { LiveRing } from "@/routes/library/paper-row";
import { cn } from "@/lib/utils";

/** Rows within this distance of the viewport load their review state. */
const NEAR_SCREEN = "240px 0px";

/** True once the element has come near the viewport (always true without IntersectionObserver). */
function useNearScreen<T extends Element>(): [React.RefObject<T | null>, boolean] {
  const ref = useRef<T>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (near || ref.current === null) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { rootMargin: NEAR_SCREEN },
    );
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, [near]);
  return [ref, near];
}

function ReviewState({ label, load }: { label: LabelOut; load: boolean }) {
  const page = useReviewPage(label.id, { enabled: load, staleTime: 60_000 });
  const build = useLabelReviewBuild(label.id, page.data);
  if (build !== null && isBuildActive(build)) {
    return (
      <span className="inline-flex items-center gap-1.5 text-accent-text">
        <LiveRing />
        {build.kind === "write" ? "Writing…" : "Rebuilding…"}
      </span>
    );
  }
  if (build?.phase === "failed") return <span className="text-danger">Build failed</span>;
  if (page.data === undefined) {
    return page.isError ? (
      <span className="text-ink-3">—</span>
    ) : (
      <span aria-hidden className="inline-block h-2.5 w-20 rounded-[4px] bg-surface-sunk" />
    );
  }
  if (!page.data.has_page) return <span>No review</span>;
  const stale = page.data.pending_papers > 0 || page.data.needs_full_rebuild;
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5">
      <span className="truncate">Review · {formatAgo(page.data.updated_at)}</span>
      {stale && (
        <StaleDot
          label={
            page.data.needs_full_rebuild
              ? "Needs a full rebuild"
              : `${page.data.pending_papers} paper${page.data.pending_papers === 1 ? "" : "s"} since the review`
          }
        />
      )}
    </span>
  );
}

export function LabelRow({ label, mergedInto }: { label: LabelOut; mergedInto?: string | null }) {
  const [ref, near] = useNearScreen<HTMLLIElement>();
  const merged = label.merged_into != null;
  const aliases = label.aliases ?? [];
  return (
    <li
      ref={ref}
      className={cn(
        "group/lrow relative isolate grid h-10 grid-cols-[minmax(0,1fr)_auto_9rem_2.5rem] items-center gap-x-3.5 border-t border-line text-[0.84375rem]",
        merged && "text-ink-2",
      )}
      data-label-id={label.id}
    >
      <span
        aria-hidden
        className="pointer-events-none absolute inset-y-0 -inset-x-2 -z-10 rounded-sm bg-surface opacity-0 shadow-sm transition-opacity duration-(--duration-fast) group-hover/lrow:opacity-100 group-has-[:focus-visible]/lrow:bg-accent-soft group-has-[:focus-visible]/lrow:opacity-100 group-has-[:focus-visible]/lrow:shadow-none"
      />
      <span className="flex min-w-0 items-baseline gap-2">
        <span
          aria-hidden
          className="inline-block size-1.5 shrink-0 translate-y-[-1px] rounded-full"
          style={{ backgroundColor: poolColor(label.pool_id) }}
        />
        <Link
          to="/labels/$labelId"
          params={{ labelId: label.id }}
          title={label.description ?? undefined}
          className={cn(
            "min-w-0 truncate outline-none after:absolute after:inset-0 after:content-['']",
            merged ? "text-ink-2" : "text-ink",
          )}
        >
          {label.name}
        </Link>
        {aliases.length > 0 && <span className="min-w-0 shrink-[4] truncate text-xs text-ink-2">{aliases.join(", ")}</span>}
      </span>
      <span className="text-right text-[0.78125rem] text-ink-2 tabular-nums">
        {label.paper_count}
        <span className="sr-only"> paper{label.paper_count === 1 ? "" : "s"}</span>
      </span>
      <span className="flex min-w-0 justify-end text-[0.78125rem] whitespace-nowrap text-ink-2">
        {merged ? (
          <span className="truncate">Merged{mergedInto != null ? ` into ${mergedInto}` : ""}</span>
        ) : (
          <ReviewState label={label} load={near} />
        )}
      </span>
      <span className="flex justify-end">
        <span className={cn(TAG, "h-[18px] px-1.5 text-[0.625rem]")}>{label.created_by === "llm" ? "LLM" : "you"}</span>
      </span>
    </li>
  );
}
