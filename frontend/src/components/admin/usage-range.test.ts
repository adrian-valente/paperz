import {
  addDays,
  chartDays,
  isEmptyRange,
  MAX_CHART_DAYS,
  presetRange,
  rangePhrase,
  resolveRange,
  shortDay,
  utcDay,
} from "@/components/admin/usage-range";

// 2026-12-07 23:30 UTC: still the 7th in UTC, already the 8th east of Greenwich.
const NOW = Date.parse("2026-12-07T23:30:00Z");

describe("usage range", () => {
  it("works on UTC days", () => {
    expect(utcDay(NOW)).toBe("2026-12-07");
    expect(addDays("2026-12-07", 1)).toBe("2026-12-08");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  });

  it("ends the presets with today (the exclusive end is tomorrow)", () => {
    expect(presetRange("7d", NOW)).toEqual({ from: "2026-12-01", to: "2026-12-08" });
    expect(presetRange("30d", NOW)).toEqual({ from: "2026-11-08", to: "2026-12-08" });
  });

  it("reads empty or malformed custom days as unbounded", () => {
    expect(resolveRange("custom", { from: "2026-11-01", to: "2026-12-01" }, NOW)).toEqual({ from: "2026-11-01", to: "2026-12-01" });
    expect(resolveRange("custom", { from: null, to: "2026-1" }, NOW)).toEqual({ from: null, to: null });
    expect(resolveRange("7d", { from: "2020-01-01", to: null }, NOW)).toEqual(presetRange("7d", NOW));
  });

  it("knows an empty range", () => {
    expect(isEmptyRange({ from: "2026-12-01", to: "2026-12-01" })).toBe(true);
    expect(isEmptyRange({ from: "2026-12-02", to: "2026-12-01" })).toBe(true);
    expect(isEmptyRange({ from: "2026-12-01", to: "2026-12-02" })).toBe(false);
    expect(isEmptyRange({ from: "2026-12-01", to: null })).toBe(false);
  });

  it("spans the bounded range, or the data on an open side", () => {
    expect(chartDays({ from: "2026-12-05", to: "2026-12-08" }, [])).toEqual(["2026-12-05", "2026-12-06", "2026-12-07"]);
    expect(chartDays({ from: null, to: null }, ["2026-12-03", "2026-12-01"])).toEqual(["2026-12-01", "2026-12-02", "2026-12-03"]);
    expect(chartDays({ from: "2026-12-06", to: null }, ["2026-12-07"])).toEqual(["2026-12-06", "2026-12-07"]);
    expect(chartDays({ from: null, to: null }, [])).toEqual([]);
    const long = chartDays({ from: "2000-01-01", to: "2026-12-08" }, []);
    expect(long).toHaveLength(MAX_CHART_DAYS);
    expect(long.at(-1)).toBe("2026-12-07");
  });

  it("says the range in words", () => {
    expect(rangePhrase("7d", presetRange("7d", NOW))).toBe("in the last 7 days");
    expect(rangePhrase("30d", presetRange("30d", NOW))).toBe("in the last 30 days");
    expect(rangePhrase("custom", { from: null, to: null })).toBe("yet");
    // The end is inclusive in words: the day before the exclusive bound.
    expect(rangePhrase("custom", { from: "2026-11-01", to: "2026-12-01" })).toBe(
      `from ${shortDay("2026-11-01")} to ${shortDay("2026-11-30")}`,
    );
    expect(rangePhrase("custom", { from: "2026-11-01", to: null })).toBe(`since ${shortDay("2026-11-01")}`);
  });
});
