/** Unit tests for the reading list's entries: day, year and letter headings with counts (partial
 * while more pages exist), skeleton rows for the next page, unique keys, and the paper-row
 * navigation helper. */
import { makeAuthor, makeListItem } from "@/components/papers/test-mocks";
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
    const entries = buildEntries(items, { grouping: "day", hasMore: false, now: NOW });
    expect(entries.map((entry) => entry.key)).toEqual(["day:2026-12-07", "a", "b", "day:2026-12-05", "c"]);
    expect(entries[0]).toMatchObject({ kind: "group", label: "Today", count: 2, partial: false });
    expect(entries[3]).toMatchObject({ kind: "group", label: "Saturday 5 December", count: 1 });
  });

  it("marks the last day partial and reserves skeleton rows while more pages exist", () => {
    const entries = buildEntries(items, { grouping: "day", hasMore: true, now: NOW });
    expect(entries[3]).toMatchObject({ kind: "group", partial: true });
    expect(entries.slice(-PENDING_ROWS).every((entry) => entry.kind === "pending")).toBe(true);
    expect(entries).toHaveLength(5 + PENDING_ROWS);
  });

  it("drops the headings for other orders", () => {
    const entries = buildEntries(items, { grouping: "none", hasMore: false, now: NOW });
    expect(entries.map((entry) => entry.kind)).toEqual(["paper", "paper", "paper"]);
  });

  it("keeps keys unique when a day comes back further down", () => {
    const shuffled = [items[0]!, items[2]!, items[1]!];
    const keys = buildEntries(shuffled, { grouping: "day", hasMore: false, now: NOW }).map((entry) => entry.key);
    expect(new Set(keys).size).toBe(keys.length);
    expect(keys).toContain("day:2026-12-07:1");
  });
});

describe("buildEntries — the groups of the other orders (S1)", () => {
  const headings = (entries: ReturnType<typeof buildEntries>) =>
    entries.flatMap((entry) => (entry.kind === "group" ? [`${entry.label} ${entry.count}${entry.partial ? "+" : ""}`] : []));

  it("groups the year orders by year, papers without a year under No year", () => {
    const items = [
      makeListItem({ id: "a", year: 2021 }),
      makeListItem({ id: "b", year: 2019 }),
      makeListItem({ id: "c", year: 2019 }),
      makeListItem({ id: "d", year: null }),
    ];
    const entries = buildEntries(items, { grouping: "year", hasMore: false, now: NOW });
    expect(headings(entries)).toEqual(["2021 1", "2019 2", "No year 1"]);
    expect(entries.map((entry) => entry.key)).toEqual(["year:2021", "a", "year:2019", "b", "c", "year:none", "d"]);
    expect(headings(buildEntries(items.slice(0, 3), { grouping: "year", hasMore: true, now: NOW }))).toEqual([
      "2021 1",
      "2019 2+",
    ]);
  });

  it("groups the title order by first letter (accents and case ignored), the others under #", () => {
    const items = [
      makeListItem({ id: "a", title: "attention is all you need" }),
      makeListItem({ id: "b", title: "Émile and the machines" }),
      makeListItem({ id: "c", title: "Emile Zola revisited" }),
      makeListItem({ id: "d", title: "Ørsted effects" }),
      makeListItem({ id: "e", title: "3D Gaussian splatting" }),
      makeListItem({ id: "f", title: "Ζήτα" }),
      makeListItem({ id: "g", title: null }),
    ];
    const entries = buildEntries(items, { grouping: "title", hasMore: false, now: NOW });
    expect(headings(entries)).toEqual(["A 1", "E 2", "O 1", "# 3"]);
    expect(entries.find((entry) => entry.key === "letter:#")).toMatchObject({ spokenLabel: "Other initials" });
  });

  it("groups the author order by the first author's family name, papers without authors last", () => {
    const items = [
      makeListItem({ id: "a", authors: [makeAuthor("Devlin, Jacob")] }),
      makeListItem({ id: "b", authors: [makeAuthor("Kaiming He")] }),
      makeListItem({ id: "c", authors: [makeAuthor("Alec Radford"), makeAuthor("Aaron Aardvark")] }),
      makeListItem({ id: "d", authors: [makeAuthor("J. W.")] }),
      makeListItem({ id: "e", authors: [makeAuthor("Γιάννης Παπαδόπουλος")] }),
      makeListItem({ id: "f", authors: [] }),
    ];
    const entries = buildEntries(items, { grouping: "author", hasMore: false, now: NOW });
    expect(headings(entries)).toEqual(["D 1", "H 1", "R 1", "W 1", "# 1", "No author 1"]);
    expect(entries.at(-2)).toMatchObject({ kind: "group", key: "author:none" });
  });
});

describe("helpers", () => {
  it("finds the nearest paper row in a direction", () => {
    const entries = buildEntries(
      [makeListItem({ id: "a", created_at: at(2026, 12, 7) }), makeListItem({ id: "b", created_at: at(2026, 12, 5) })],
      { grouping: "day", hasMore: true, now: NOW },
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
