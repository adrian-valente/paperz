/**
 * Shared class names of the labels and review pages (sprint 5, slide 09), on the theme tokens:
 * the deck's outlined tag (`rr-tag`) and its soft-green button (`rr-btn soft`, "Update now").
 * The other buttons come from `components/papers/paper-ui.ts`.
 */

/** The outlined small tag (`rr-tag`): pool names, "LLM" / "you", "manual", "archived". */
export const TAG =
  "inline-flex h-5 shrink-0 items-center rounded-xs px-[7px] text-[0.6875rem] font-semibold tracking-[0.02em] whitespace-nowrap text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)]";

/** The soft green action (`rr-btn soft`): the label's update when papers are pending. */
export const SOFT_BUTTON =
  "h-(--height-control) gap-[7px] rounded-sm border-0 bg-accent-soft px-[13px] text-[0.84375rem] font-[560] text-accent-ink shadow-none hover:bg-accent-soft/70 hover:text-accent-ink [&_svg]:text-accent-ink [&_svg:not([class*='size-'])]:size-4";
