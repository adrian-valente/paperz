/** Shared classes of the source list's rows (A1, `.rr-item` in the deck's `app.css`). */

import { cn } from "@/lib/utils";

export const NAV_ROW_CLASS = cn(
  "flex h-[30px] min-w-0 items-center gap-2.5 rounded-sm px-2.5 text-[0.84375rem] leading-[18px] whitespace-nowrap text-ink",
  "outline-none transition-colors duration-(--duration-fast) hover:bg-ink/[0.045] focus-visible:ring-2 focus-visible:ring-ring/50",
);

/** The current place: a raised surface (the icon turns green in the row itself). */
export const NAV_ROW_ACTIVE_CLASS = "bg-surface font-[560] shadow-xs hover:bg-surface";

/** A section label (LIBRARY, LABELS, EXPLORE). */
export const NAV_SECTION_CLASS = "caps flex items-center px-2.5 pt-3 pb-1.5 text-[0.65625rem]";
