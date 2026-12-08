/**
 * Skeletons in the final layout (never spinners for page content): they reserve the exact
 * height of what replaces them, so nothing shifts when data arrives. Blocks are the sunken
 * surface; a whole skeleton pulses as one (opacity only, off under reduced motion). Each
 * skeleton is a `status` region named "Loading …" for assistive technology.
 */

import type { CSSProperties, ReactNode } from "react";

import { cn } from "@/lib/utils";

/** Deterministic widths (%) so repeated rows do not look stamped. */
const WIDTHS = [74, 58, 83, 66, 79, 61, 70, 87] as const;

function widthAt(index: number, offset = 0): string {
  return `${WIDTHS[(index + offset) % WIDTHS.length] ?? 70}%`;
}

export function SkeletonBlock({ className, style }: { className?: string; style?: CSSProperties }) {
  return <div aria-hidden className={cn("rounded-[6px] bg-surface-sunk", className)} style={style} />;
}

function SkeletonRegion({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div role="status" aria-label={label} aria-busy className={cn("motion-safe:animate-pulse", className)}>
      {children}
    </div>
  );
}

/** One library row (60 px): serif title, meta line, type tag on the right. */
export function SkeletonListRow({ index = 0, className }: { index?: number; className?: string }) {
  return (
    <div
      className={cn(
        "grid h-(--height-list-row) grid-cols-[minmax(0,1fr)_auto] items-center gap-x-6 border-b border-line px-1",
        className,
      )}
    >
      <div className="flex min-w-0 flex-col gap-2">
        <SkeletonBlock className="h-3.5" style={{ width: widthAt(index) }} />
        <SkeletonBlock className="h-2.5" style={{ width: widthAt(index, 3) }} />
      </div>
      <SkeletonBlock className="h-2.5 w-16" />
    </div>
  );
}

/** A list of `rows` library-style rows. */
export function SkeletonList({
  rows = 8,
  label = "Loading list",
  className,
}: {
  rows?: number;
  label?: string;
  className?: string;
}) {
  return (
    <SkeletonRegion label={label} className={className}>
      {Array.from({ length: rows }, (_, index) => (
        <SkeletonListRow key={index} index={index} />
      ))}
    </SkeletonRegion>
  );
}

/** One disclosure row (52 px): icon, title, preview. */
export function SkeletonDisclosureRow({ index = 0 }: { index?: number }) {
  return (
    <div className="grid h-(--height-row) grid-cols-[1.25rem_minmax(0,8.25rem)_minmax(0,1fr)] items-center gap-x-3 px-4">
      <SkeletonBlock className="size-4 rounded-[4px]" />
      <SkeletonBlock className="h-3 w-20" />
      <SkeletonBlock className="h-2.5" style={{ width: widthAt(index, 1) }} />
    </div>
  );
}

/** The paper header of A2: type eyebrow, two-line serif title, authors, year · venue, the action
 *  row, the TL;DR and the labels line, at their final heights. */
export function SkeletonPaperHeader({
  label = "Loading paper",
  className,
}: {
  label?: string;
  className?: string;
}) {
  return (
    <SkeletonRegion label={label} className={cn("w-full max-w-(--width-column)", className)}>
      <div className="flex h-[18px] items-center">
        <SkeletonBlock className="h-3 w-20" />
      </div>
      <div className="mt-2 flex flex-col gap-2.5 py-1">
        <SkeletonBlock className="h-[26px] w-[92%]" />
        <SkeletonBlock className="h-[26px] w-[64%]" />
      </div>
      <div className="mt-2.5 flex h-[21px] items-center">
        <SkeletonBlock className="h-3 w-[46%]" />
      </div>
      <div className="mt-1 flex h-[18px] items-center">
        <SkeletonBlock className="h-2.5 w-[34%]" />
      </div>
      <div className="mt-5 flex gap-2">
        <SkeletonBlock className="h-(--height-control) w-20 rounded-sm" />
        <SkeletonBlock className="h-(--height-control) w-20 rounded-sm" />
        <SkeletonBlock className="h-(--height-control) w-[72px] rounded-sm" />
        <SkeletonBlock className="h-(--height-control) w-(--height-control) rounded-sm" />
      </div>
      <div className="mt-6 flex flex-col gap-3">
        {[96, 92, 98, 89, 54].map((width) => (
          <SkeletonBlock key={width} className="h-4" style={{ width: `${width}%` }} />
        ))}
      </div>
      <div className="mt-6 flex h-7 items-center gap-2">
        <SkeletonBlock className="h-2.5 w-12" />
        <SkeletonBlock className="h-7 w-28 rounded-full" />
        <SkeletonBlock className="h-7 w-20 rounded-full" />
      </div>
    </SkeletonRegion>
  );
}

/** A disclosure group of `rows` rows under its section label. */
export function SkeletonDisclosureGroup({ rows = 4, label = "Loading sections" }: { rows?: number; label?: string }) {
  return (
    <SkeletonRegion label={label}>
      <div className="px-4 pb-2">
        <SkeletonBlock className="h-2.5 w-16" />
      </div>
      <div className="overflow-clip rounded-lg bg-surface shadow-sm [&>*+*]:border-t [&>*+*]:border-line">
        {Array.from({ length: rows }, (_, index) => (
          <SkeletonDisclosureRow key={index} index={index} />
        ))}
      </div>
    </SkeletonRegion>
  );
}
