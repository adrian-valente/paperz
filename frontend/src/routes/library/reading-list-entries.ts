/**
 * The entries of the A5 reading list (slide 02): paper rows, the day headings of the default
 * sort ("Today", "Saturday 5 December" with the day's count), and the skeleton rows reserved at
 * the end while more pages exist. Every entry has the same fixed height, so the list is one
 * index space for `useWindowedList` and nothing moves when a page arrives.
 *
 * Days are the reader's local calendar days. The list is ordered by `created_at` descending, so
 * a day's papers are contiguous; the last day of the loaded pages may continue on the next page,
 * so its count is shown as a lower bound ("12+ papers") until that page arrives.
 */

import type { PaperListItem } from "@/components/papers/use-papers";

export type ReadingListEntry =
  | { kind: "day"; key: string; label: string; count: number; partial: boolean }
  | { kind: "paper"; key: string; item: PaperListItem }
  | { kind: "pending"; key: string };

/** Skeleton rows appended while the next page is not loaded yet. */
export const PENDING_ROWS = 3;

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/** The local calendar day of an ISO datetime, `YYYY-MM-DD` (the raw value when unparseable). */
export function dayKey(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

const DATE_PARTS = new Intl.DateTimeFormat("en-GB", {
  weekday: "long",
  day: "numeric",
  month: "long",
  year: "numeric",
});

/** "Today", "Yesterday", "Saturday 5 December", or with the year when it is not this year. */
export function dayLabel(key: string, now: Date): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(key);
  if (match === null) return key;
  const [, year, month, day] = match;
  const date = new Date(Number(year), Number(month) - 1, Number(day));
  if (key === dayKey(now.toISOString())) return "Today";
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (key === dayKey(yesterday.toISOString())) return "Yesterday";
  const parts = Object.fromEntries(
    DATE_PARTS.formatToParts(date).map((part) => [part.type, part.value]),
  ) as Partial<Record<Intl.DateTimeFormatPartTypes, string>>;
  const label = `${parts.weekday ?? ""} ${parts.day ?? ""} ${parts.month ?? ""}`;
  return date.getFullYear() === now.getFullYear() ? label : `${label} ${parts.year ?? ""}`;
}

export interface BuildEntriesOptions {
  /** Day headings (the default sort, "Recently added"). */
  groupByDay: boolean;
  /** More pages exist: reserve skeleton rows and mark the last day's count as partial. */
  hasMore: boolean;
  now: Date;
}

export function buildEntries(
  items: readonly PaperListItem[],
  { groupByDay, hasMore, now }: BuildEntriesOptions,
): ReadingListEntry[] {
  const entries: ReadingListEntry[] = [];
  if (!groupByDay) {
    for (const item of items) entries.push({ kind: "paper", key: item.id, item });
  } else {
    let heading: Extract<ReadingListEntry, { kind: "day" }> | null = null;
    let headingDay: string | null = null;
    // A day seen again further down (out-of-order rows) gets its own heading with a unique key.
    const seen = new Map<string, number>();
    for (const item of items) {
      const day = dayKey(item.created_at);
      if (heading === null || headingDay !== day) {
        const repeat = seen.get(day) ?? 0;
        seen.set(day, repeat + 1);
        const key = repeat === 0 ? `day:${day}` : `day:${day}:${repeat}`;
        heading = { kind: "day", key, label: dayLabel(day, now), count: 0, partial: false };
        headingDay = day;
        entries.push(heading);
      }
      heading.count += 1;
      entries.push({ kind: "paper", key: item.id, item });
    }
    if (heading !== null && hasMore) heading.partial = true;
  }
  if (hasMore) {
    for (let index = 0; index < PENDING_ROWS; index += 1) {
      entries.push({ kind: "pending", key: `pending:${index}` });
    }
  }
  return entries;
}

/** The nearest paper entry from `index` in `direction` (inclusive), or -1. */
export function nearestPaperIndex(
  entries: readonly ReadingListEntry[],
  index: number,
  direction: 1 | -1,
): number {
  for (let at = Math.max(0, Math.min(entries.length - 1, index)); at >= 0 && at < entries.length; at += direction) {
    if (entries[at]?.kind === "paper") return at;
  }
  return -1;
}

/** "2 papers", "1 paper", "12+ papers". */
export function papersCountLabel(count: number, partial = false): string {
  return `${count}${partial ? "+" : ""} ${count === 1 && !partial ? "paper" : "papers"}`;
}
