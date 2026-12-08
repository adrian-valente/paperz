/**
 * The way back of a page that sits below a list or a place (slides 04, 08, 09, 13): the paper page
 * to the list it was opened from, the label page to All labels, the admin pages to Settings ›
 * Administration, the reader to its paper. One quiet "‹ Label" link with one style, in one place:
 * the top-left corner of the content area, in a 44 px bar with 12 px sides (the reader's toolbar
 * has the same geometry, so its title sits exactly there too); in the narrow window, in the shell's
 * top bar next to the sidebar button (`useShell().topBarSlot`).
 */

import { ChevronLeftIcon } from "lucide-react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";

import { useShell } from "@/components/layout/shell-context";

export const BACK_LINK_CLASS =
  "inline-flex h-7 max-w-80 min-w-0 shrink items-center gap-1 rounded-sm pr-2 pl-1 text-[0.8125rem] text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60";

/** The chevron and the (ellipsized) label of a back link. */
export function BackLinkLabel({ children }: { children: ReactNode }) {
  return (
    <>
      <ChevronLeftIcon aria-hidden className="size-4 shrink-0" />
      <span className="min-w-0 truncate">{children}</span>
    </>
  );
}

/**
 * Places a page's back link: in the narrow window's top bar, else in a 44 px bar at the top-left
 * corner of the content area. The bar undoes the shell's 24 px page padding (`p-6` on `<main>`) so
 * it starts at the corner, and keeps the page's content where the padding put it (76 px down).
 */
export function PageBackBar({ children }: { children: ReactNode }) {
  const { topBarSlot } = useShell();
  if (topBarSlot !== null) return createPortal(children, topBarSlot);
  return <div className="-mx-6 -mt-6 mb-8 flex h-11 min-w-0 items-center px-3">{children}</div>;
}
