/**
 * The reader while the PDF loads (sprint 5: skeletons, not spinners): blank paper pages at a
 * letter page's aspect ratio, where the real pages will be — full width below 1100 px of viewer
 * width, beside the margin column from 1100 px (a container query on the viewer, the same rule
 * as `reader-geometry.ts`) — with faint text lines that pulse once a second (opacity, off under
 * reduced motion). The toolbar's controls wait as quiet blocks of their final width.
 */

import { SkeletonBlock } from "@/components/primitives/skeletons";
import { STACK_TOP } from "@/components/reader/reader-geometry";

/** Deterministic text-line widths (%), so the skeleton page does not look stamped. */
const LINES = [100, 96, 100, 92, 98, 100, 64, 0, 100, 97, 100, 94, 100, 88, 100, 71];

/** A skeleton page, in the page's paper colours (in dark the same dimmed paper as `reader.css`). */
function SkeletonPaper() {
  return (
    <div
      className="aspect-[612/792] w-full rounded-[2px] bg-white px-[11%] dark:bg-[#ece6da] pt-[10%] shadow-[0_0_0_1px_rgb(38_34_29/0.08),0_10px_28px_-14px_rgb(38_34_29/0.24)]"
      aria-hidden
    >
      <div className="mx-auto h-[2.2%] w-[62%] rounded-[2px] bg-[#e4dfd5] dark:bg-[#d6cdbb]" />
      <div className="mx-auto mt-[1.6%] h-[1.4%] w-[44%] rounded-[2px] bg-[#ece8e0] dark:bg-[#ddd5c5]" />
      <div className="mt-[6%] flex flex-col gap-[1.15cqw]">
        {LINES.map((width, index) =>
          width === 0 ? (
            <div key={index} className="h-[0.9cqw]" />
          ) : (
            <div key={index} className="h-[0.9cqw] rounded-[2px] bg-[#ece8e0] dark:bg-[#ddd5c5]" style={{ width: `${width}%` }} />
          ),
        )}
      </div>
    </div>
  );
}

/** Two skeleton pages in the reader's page column; place it in the viewer frame, a container
 * named `reader` (`@container/reader`). */
export function ReaderPagesSkeleton({ label = "Loading the PDF" }: { label?: string }) {
  return (
    <div
      role="status"
      aria-label={label}
      aria-busy
      className="motion-safe:animate-pulse"
      style={{ paddingTop: STACK_TOP }}
      data-testid="reader-skeleton"
    >
      {/* The page column of `readerGeometry`: 16 px sides below 1100 px of viewer; from 1100 px
          32 px sides and the margin column (32 + 236 px) on its right; the page at most 920 px
          wide (MAX_FIT_PAGE_WIDTH), the whole centred. */}
      <div className="mx-auto w-[calc(100%-32px)] max-w-[920px] @min-[1100px]/reader:w-[calc(100%-64px)] @min-[1100px]/reader:max-w-[1188px] @min-[1100px]/reader:pr-[268px]">
        <div className="@container flex flex-col gap-6">
          <SkeletonPaper />
          <SkeletonPaper />
        </div>
      </div>
    </div>
  );
}

/** Quiet blocks in place of the toolbar's middle and right controls while the PDF loads. */
export function ToolbarSkeleton({ part }: { part: "center" | "end" }) {
  return part === "center" ? (
    <SkeletonBlock className="h-6 w-[104px]" />
  ) : (
    <SkeletonBlock className="h-6 w-[148px]" />
  );
}
