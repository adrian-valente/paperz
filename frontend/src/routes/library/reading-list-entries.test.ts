/** Unit tests for the reading list's entries: day headings with counts (partial while more pages
 * exist), skeleton rows for the next page, unique keys, and the paper-row navigation helper. */
import { makeListItem } from "@/components/papers/test-mocks";
import {
  buildEntries,
  dayKey,
  dayLabel,
  nearestPaperIndex,
  papersCountLabel,
  PENDING_ROWS,
} from "@/routes/library/reading-list-entries";

const NOW = new Date(2026, 11, 7, 10, 30); // Monday 7 December 2026, local time
const at = (year: number, month: number, day: number, hour = 12) =>
  new Date(year, month - 1, day, hour).toISOString();

describe("day labels", () => {
  it("names today and yesterday, then the weekday and date (with the year when not this year)", () => {
    expect(dayLabel(dayKey(at(2026, 12, 7, 1)), NOW)).toBe("Today");
    expect(dayLabel(dayKey(at(2026, 12, 6, 23)), NOW)).toBe("Yesterday");
    expect(dayLabel(dayKey(at(2026, 12, 5)), NOW)).toBe("Saturday 5 December");
    expect(dayLabel(dayKey(at(2025, 12, 5)), NOW)).toBe("Friday 5 December 2025");
  });

  it("uses the local calendar day", () => {
    expect(dayKey(new Date(2026, 0, 2, 0, 5).toISOString())).toBe("2026-01-02");
    expect(dayKey("not a date")).toBe("not a date");
  });
});

describe("buildEntries", () => {
  const items = [
    makeListItem({ id: "a", created_at: at(2026, 12, 7, 9) }),
    makeListItem({ id: "b", created_at: at(2026, 12, 7, 8) }),
    makeListItem({ id: "c", created_at: at(2026, 12, 5) }),
  ];

  it("puts a heading with the day's count before each day's rows", () => {
    const entries = buildEntries(items, { groupByDay: true, hasMore: false, now: NOW });
    expect(entries.map((entry) => entry.key)).toEqual(["day:2026-12-07", "a", "b", "day:2026-12-05", "c"]);
    expect(entries[0]).toMatchObject({ kind: "day", label: "Today", count: 2, partial: false });
    expect(entries[3]).toMatchObject({ kind: "day", label: "Saturday 5 December", count: 1 });
  });

  it("marks the last day partial and reserves skeleton rows while more pages exist", () => {
    const entries = buildEntries(items, { groupByDay: true, hasMore: true, now: NOW });
    expect(entries[3]).toMatchObject({ kind: "day", partial: true });
    expect(entries.slice(-PENDING_ROWS).every((entry) => entry.kind === "pending")).toBe(true);
    expect(entries).toHaveLength(5 + PENDING_ROWS);
  });

  it("drops the headings for other orders", () => {
    const entries = buildEntries(items, { groupByDay: false, hasMore: false, now: NOW });
    expect(entries.map((entry) => entry.kind)).toEqual(["paper", "paper", "paper"]);
  });

  it("keeps keys unique when a day comes back further down", () => {
    const shuffled = [items[0]!, items[2]!, items[1]!];
    const keys = buildEntries(shuffled, { groupByDay: true, hasMore: false, now: NOW }).map((entry) => entry.key);
    expect(new Set(keys).size).toBe(keys.length);
    expect(keys).toContain("day:2026-12-07:1");
  });
});

describe("helpers", () => {
  it("finds the nearest paper row in a direction", () => {
    const entries = buildEntries(
      [makeListItem({ id: "a", created_at: at(2026, 12, 7) }), makeListItem({ id: "b", created_at: at(2026, 12, 5) })],
      { groupByDay: true, hasMore: true, now: NOW },
    );
    // day, a, day, b, pending × 3
    expect(nearestPaperIndex(entries, 0, 1)).toBe(1);
    expect(nearestPaperIndex(entries, 2, 1)).toBe(3);
    expect(nearestPaperIndex(entries, 2, -1)).toBe(1);
    expect(nearestPaperIndex(entries, 6, 1)).toBe(-1);
  });

  it("counts papers in words", () => {
    expect(papersCountLabel(1)).toBe("1 paper");
    expect(papersCountLabel(2)).toBe("2 papers");
    expect(papersCountLabel(1, true)).toBe("1+ papers");
    expect(papersCountLabel(0)).toBe("0 papers");
  });
});
