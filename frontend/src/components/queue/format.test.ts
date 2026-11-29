import { formatCost, formatDuration, formatEta } from "@/components/queue/format";

describe("formatDuration", () => {
  it.each([
    [0, "0s"],
    [7, "7s"],
    [59, "59s"],
    [60, "1m"],
    [65, "1m 05s"],
    [188, "3m 08s"],
    [3599, "59m 59s"],
    [3600, "1h"],
    [3661, "1h 01m"],
    [36_610, "10h 10m"],
    [-5, "0s"],
    [Number.NaN, "0s"],
    [65.4, "1m 05s"],
    [187.5, "3m 08s"],
  ])("formats %s seconds as %s", (input, expected) => {
    expect(formatDuration(input)).toBe(expected);
  });
});

describe("formatEta", () => {
  it("formats a known ETA", () => {
    expect(formatEta(187.5)).toBe("3m 08s");
    expect(formatEta(45)).toBe("45s");
  });

  it("says unknown when there is no estimate", () => {
    expect(formatEta(null)).toBe("unknown");
    expect(formatEta(undefined)).toBe("unknown");
    expect(formatEta(Number.NaN)).toBe("unknown");
  });
});

describe("formatCost", () => {
  it("formats dollars with cents, tiny amounts and the unknown case", () => {
    expect(formatCost(1.234)).toBe("$1.23");
    expect(formatCost(0)).toBe("$0.00");
    expect(formatCost(0.004)).toBe("< $0.01");
    expect(formatCost(null)).toBe("—");
    expect(formatCost(undefined)).toBe("—");
  });
});
