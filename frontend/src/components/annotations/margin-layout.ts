/**
 * Placement of the margin notes of one page (A6, slide 08): each card wants to sit level with
 * its highlight (`desired`, px from the page top); cards never overlap, keep `gap` px between
 * them, and stay within the page's band (`[0, limit]`: the page plus the gap below it, so the
 * notes of two pages never meet). Pure and unit-tested.
 *
 * - Cards keep their place when they can; a card that would overlap the one above is pushed
 *   down; the ones pushed past the bottom are pulled back up (the stack climbs from the limit).
 * - The selected card, when there is one and it fits, sits exactly level with its highlight and
 *   the others make room around it.
 * - When the band cannot hold every card, the last ones (never the selected one) are left out
 *   and summed up in one line at the bottom ("2 more on this page"), which needs
 *   `summaryHeight` px.
 */

export interface MarginItem {
  id: string;
  /** Where the card wants its top, px from the page top. */
  desired: number;
  /** The card's measured height. */
  height: number;
}

export interface MarginLayout {
  /** Top of each placed card, by id. */
  tops: Map<string, number>;
  /** Cards left out (in reading order), summed up in the summary line. */
  overflow: string[];
  /** Top of the summary line, when some cards were left out. */
  summaryTop: number | null;
}

export interface MarginLayoutOptions {
  /** Bottom of the band, px from the page top. */
  limit: number;
  gap?: number;
  selectedId?: string | null;
  /** Height of the "N more" line. */
  summaryHeight?: number;
}

/** Push-down then pull-up placement; `null` when the cards do not fit in `[0, limit]`. */
function placeStack(items: readonly MarginItem[], limit: number, gap: number): number[] | null {
  const tops: number[] = [];
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i]!;
    const floor = i === 0 ? 0 : tops[i - 1]! + items[i - 1]!.height + gap;
    tops.push(Math.max(item.desired, floor));
  }
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i]!;
    const ceiling = i === items.length - 1 ? limit - item.height : tops[i + 1]! - gap - item.height;
    tops[i] = Math.min(tops[i]!, ceiling);
  }
  return tops.length === 0 || tops[0]! >= 0 ? tops : null;
}

/** The selected card exactly at its place, the others around it; `null` when that does not fit. */
function placeAround(items: readonly MarginItem[], anchor: number, limit: number, gap: number): number[] | null {
  const tops: number[] = new Array<number>(items.length);
  const selected = items[anchor]!;
  tops[anchor] = Math.min(Math.max(selected.desired, 0), limit - selected.height);
  for (let i = anchor - 1; i >= 0; i -= 1) {
    tops[i] = Math.min(items[i]!.desired, tops[i + 1]! - gap - items[i]!.height);
  }
  for (let i = anchor + 1; i < items.length; i += 1) {
    tops[i] = Math.max(items[i]!.desired, tops[i - 1]! + items[i - 1]!.height + gap);
  }
  const last = items.length - 1;
  if (tops[0]! < 0 || tops[last]! + items[last]!.height > limit) return null;
  return tops;
}

export function layoutMarginNotes(items: readonly MarginItem[], options: MarginLayoutOptions): MarginLayout {
  const { limit, gap = 8, selectedId = null, summaryHeight = 20 } = options;
  const sorted = [...items].sort((a, b) => a.desired - b.desired);
  let kept = sorted;
  const overflow: MarginItem[] = [];
  let band = limit;
  for (;;) {
    const anchor = selectedId == null ? -1 : kept.findIndex((item) => item.id === selectedId);
    const tops = (anchor >= 0 ? placeAround(kept, anchor, band, gap) : null) ?? placeStack(kept, band, gap);
    if (tops != null) {
      const placed = new Map(kept.map((item, index) => [item.id, tops[index]!] as [string, number]));
      if (overflow.length === 0) return { tops: placed, overflow: [], summaryTop: null };
      const lastBottom = kept.reduce((bottom, item, index) => Math.max(bottom, tops[index]! + item.height), 0);
      return {
        tops: placed,
        overflow: overflow.map((item) => item.id).reverse(),
        summaryTop: Math.min(limit - summaryHeight, kept.length === 0 ? 0 : lastBottom + gap),
      };
    }
    // Leave out the lowest card that is not the selected one, and keep room for the summary.
    let drop = kept.length - 1;
    while (drop >= 0 && kept[drop]!.id === selectedId) drop -= 1;
    if (drop < 0) {
      // Only the selected card is left and it does not fit: it starts at the top of the band.
      const only = kept[0];
      return {
        tops: new Map(only == null ? [] : [[only.id, 0]]),
        overflow: overflow.map((item) => item.id).reverse(),
        summaryTop: overflow.length > 0 ? Math.max(0, limit - summaryHeight) : null,
      };
    }
    overflow.push(kept[drop]!);
    kept = kept.filter((_, index) => index !== drop);
    if (overflow.length === 1) band = limit - summaryHeight - gap;
  }
}
