/**
 * The entries of the A5 reading list (slide 02): paper rows, the group headings of the order
 * (with the group's count), and the skeleton rows reserved at the end while more pages exist.
 * Every entry has the same fixed height, so the list is one index space for `useWindowedList`
 * and nothing moves when a page arrives.
 *
 * Groups follow the library's sort (follow-up S1): the day added under "Recently added"
 * ("Today", "Saturday 5 December", the reader's local calendar days), the year under the year
 * orders ("2019", "No year"), the first letter under the alphabetical ones ("A"…"Z", "#" for
 * the others; the first author's family name, or "No author", under First author). The list
 * arrives in that order from the API, so a group's papers are contiguous; the last group of the
 * loaded pages may continue on the next page, so its count is shown as a lower bound
 * ("12+ papers") until that page arrives.
 */

import type { PaperListItem } from "@/components/papers/use-papers";
import { familyName, letterGroup } from "@/routes/library/sort-keys";

/** How the list is grouped: by the order it is in, or not at all. */
export type ReadingListGrouping = "none" | "day" | "year" | "title" | "author";

export type ReadingListEntry =
  | {
      kind: "group";
      key: string;
      label: string;
      /** The heading's accessible name when the label alone says too little ("#"). */
      spokenLabel?: string;
      count: number;
      partial: boolean;
    }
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

/** The heading "#" stands for every initial that is not a Latin letter. */
const OTHER_INITIALS = "Other initials";

/** The group of a paper under `grouping` (its heading's key and words), or null. */
export function groupOf(
  item: PaperListItem,
  grouping: ReadingListGrouping,
  now: Date,
): { key: string; label: string; spokenLabel?: string } | null {
  switch (grouping) {
    case "none":
      return null;
    case "day": {
      const day = dayKey(item.created_at);
      return { key: `day:${day}`, label: dayLabel(day, now) };
    }
    case "year":
      return item.year == null
        ? { key: "year:none", label: "No year" }
        : { key: `year:${item.year}`, label: String(item.year) };
    case "title":
    case "author": {
      const text = grouping === "title" ? item.title : familyName(item.authors[0]?.name);
      if (grouping === "author" && text === null) return { key: "author:none", label: "No author" };
      const letter = letterGroup(text);
      return letter === "#"
        ? { key: "letter:#", label: "#", spokenLabel: OTHER_INITIALS }
        : { key: `letter:${letter}`, label: letter };
    }
  }
}

export interface BuildEntriesOptions {
  /** The headings: the order's groups, or none. */
  grouping: ReadingListGrouping;
  /** More pages exist: reserve skeleton rows and mark the last group's count as partial. */
  hasMore: boolean;
  now: Date;
}

export function buildEntries(
  items: readonly PaperListItem[],
  { grouping, hasMore, now }: BuildEntriesOptions,
): ReadingListEntry[] {
  const entries: ReadingListEntry[] = [];
  let heading: Extract<ReadingListEntry, { kind: "group" }> | null = null;
  let headingKey: string | null = null;
  // A group seen again further down (out-of-order rows) gets its own heading with a unique key.
  const seen = new Map<string, number>();
  for (const item of items) {
    const group = groupOf(item, grouping, now);
    if (group !== null && (heading === null || headingKey !== group.key)) {
      const repeat = seen.get(group.key) ?? 0;
      seen.set(group.key, repeat + 1);
      heading = {
        kind: "group",
        key: repeat === 0 ? group.key : `${group.key}:${repeat}`,
        label: group.label,
        ...(group.spokenLabel === undefined ? {} : { spokenLabel: group.spokenLabel }),
        count: 0,
        partial: false,
      };
      headingKey = group.key;
      entries.push(heading);
    }
    if (heading !== null) heading.count += 1;
    entries.push({ kind: "paper", key: item.id, item });
  }
  if (heading !== null && hasMore) heading.partial = true;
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
