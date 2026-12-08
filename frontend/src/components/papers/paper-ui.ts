/**
 * Shared class names and small DOM helpers of the paper page (sprint 5, slides 04, 05): the
 * deck's buttons (`rr-btn`), links, chips and panel parts on the theme tokens, so every section
 * looks the same without new `components/ui` variants.
 */

import { prefersReducedMotion } from "@/lib/motion";

/** The deck's surface button (`rr-btn`): 32 px, 8 px radius, raised surface. */
export const ACTION_BUTTON =
  "h-(--height-control) gap-[7px] rounded-sm border-0 bg-surface px-[13px] text-[0.84375rem] font-[560] text-ink shadow-sm hover:bg-surface-2 hover:text-ink dark:border-0 dark:bg-surface dark:hover:bg-surface-2 [&_svg]:text-ink-2 [&_svg:not([class*='size-'])]:size-4";

/** The filled green button (`rr-btn primary`): Read. */
export const PRIMARY_BUTTON =
  "h-(--height-control) gap-[7px] rounded-sm bg-primary px-[13px] text-[0.84375rem] font-[560] text-primary-foreground shadow-none hover:bg-accent-hover [&_svg]:text-primary-foreground [&_svg:not([class*='size-'])]:size-4";

/** The small surface button (`rr-btn sm`) of panels and footers. */
export const SMALL_BUTTON =
  "h-7 gap-1.5 rounded-sm border-0 bg-surface px-2.5 text-[0.78125rem] font-[560] text-ink shadow-sm hover:bg-surface-2 hover:text-ink dark:border-0 dark:bg-surface dark:hover:bg-surface-2 [&_svg]:text-ink-2 [&_svg:not([class*='size-'])]:size-3.5";

/** A transparent text button (`rr-btn quiet`). */
export const QUIET_BUTTON =
  "h-7 gap-1.5 rounded-sm bg-transparent px-2 text-[0.78125rem] font-[560] text-ink-2 shadow-none hover:bg-surface-2 hover:text-ink [&_svg:not([class*='size-'])]:size-3.5";

/** An accent text link or link-styled button (`rr-lnk`). */
export const LINK = "font-[540] text-accent-text underline-offset-2 hover:underline focus-visible:underline outline-none";

/** The panel footer (`rr-panel-foot`): meta on the left, actions on the right. */
export const PANEL_FOOT =
  "mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-line pt-3 text-[0.78125rem] text-ink-2";

/** Key-value rows of the Details and Processing panels (`120px 1fr auto`). */
export const KV_ROW =
  "grid grid-cols-[7.5rem_minmax(0,1fr)_auto] items-baseline gap-3 border-t border-line py-[5px] first:border-t-0";

/** Opens or closes a disclosure row of the page by id, through its own header (so the row
 * remembers the state and plays its unfold), and optionally scrolls it into view. Returns the
 * row's section element. */
export function setDisclosureRowOpen(
  id: string,
  open: boolean,
  options: { scroll?: boolean; focusHeader?: boolean } = {},
): HTMLElement | null {
  const section = document.getElementById(`disclosure-${id}`);
  if (section === null) return null;
  const button = section.querySelector<HTMLButtonElement>(":scope > h2 button, :scope > h3 button, :scope > h4 button");
  if (button !== null && (button.getAttribute("aria-expanded") === "true") !== open) button.click();
  if (options.focusHeader === true) button?.focus({ preventScroll: true });
  if (options.scroll === true) {
    section.scrollIntoView?.({ block: "start", behavior: prefersReducedMotion() ? "auto" : "smooth" });
  }
  return section;
}
