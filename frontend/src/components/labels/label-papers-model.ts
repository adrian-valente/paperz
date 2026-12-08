/**
 * The order and the one-line preview of a label's papers (the label page's Papers row): kept
 * papers first, oldest first, the papers the user removed the label from last; the preview reads
 * "Belytschko 1984 · Olovsson 2005 · Fang 2017".
 */

import { isRemoved, type LabelPaperEntry } from "@/components/labels/use-labels";
import { surnameOf } from "@/components/reviews/author-year";

/** Kept papers first, oldest first (undated last), then the removed ones. */
export function sortLabelPapers(entries: readonly LabelPaperEntry[]): LabelPaperEntry[] {
  return [...entries].sort((a, b) => {
    const removed = Number(isRemoved(a)) - Number(isRemoved(b));
    if (removed !== 0) return removed;
    const year = (a.paper.year ?? Number.POSITIVE_INFINITY) - (b.paper.year ?? Number.POSITIVE_INFINITY);
    if (year !== 0 && !Number.isNaN(year)) return year;
    return (a.paper.title ?? "").localeCompare(b.paper.title ?? "");
  });
}

/** "Belytschko 1984 · Olovsson 2005 · Fang 2017" — the kept papers, as sorted. */
export function papersPreview(entries: readonly LabelPaperEntry[], shown = 6): string {
  return entries
    .filter((entry) => !isRemoved(entry))
    .slice(0, shown)
    .map(({ paper }) => {
      const author = paper.authors[0] === undefined ? "" : surnameOf(paper.authors[0].name);
      const who = author !== "" ? author : (paper.title ?? "Untitled").split(/\s+/).slice(0, 2).join(" ");
      return paper.year != null ? `${who} ${paper.year}` : who;
    })
    .join(" · ");
}

