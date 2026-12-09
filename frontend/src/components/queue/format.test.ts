import { formatApproxDuration, formatClock, formatCost, formatUntil } from "@/components/queue/format";

describe("formatCost", () => {
  it("formats dollars with cents, tiny amounts and the unknown case", () => {
    expect(formatCost(1.234)).toBe("$1.23");
    expect(formatCost(0)).toBe("$0.00");
    expect(formatCost(0.004)).toBe("< $0.01");
    expect(formatCost(null)).toBe("—");
    expect(formatCost(undefined)).toBe("—");
  });
});

describe("formatClock", () => {
  it.each([
    [0, "0:00"],
    [21, "0:21"],
    [102, "1:42"],
    [3723, "1:02:03"],
    [-4, "0:00"],
    [Number.NaN, "0:00"],
  ])("%s s → %s", (seconds, expected) => {
    expect(formatClock(seconds)).toBe(expected);
  });
});

describe("formatApproxDuration", () => {
  it.each([
    [null, null],
    [undefined, null],
    [20, "< 1 min"],
    [187.5, "≈ 3 min"],
    [1080, "≈ 18 min"],
    [3600, "≈ 1 h"],
    [7500, "≈ 2 h 05 min"],
  ])("%s s → %s", (seconds, expected) => {
    expect(formatApproxDuration(seconds)).toBe(expected);
  });

  it("says when a paused source retries", () => {
    const now = Date.parse("2026-12-07T10:30:00Z");
    expect(formatUntil("2026-12-07T10:34:00Z", now)).toBe("in 4 min");
    expect(formatUntil("2026-12-07T10:30:20Z", now)).toBe("any moment now");
  });
});
