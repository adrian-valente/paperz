import { formatRelativeTime } from "@/routes/needs-pdf/format-relative";

const NOW = new Date("2026-12-04T12:00:00Z");

describe("formatRelativeTime", () => {
  it("returns 'never' for null", () => {
    expect(formatRelativeTime(null, NOW)).toBe("never");
  });

  it("returns the raw value when unparseable", () => {
    expect(formatRelativeTime("not-a-date", NOW)).toBe("not-a-date");
  });

  it("formats seconds, minutes, hours and days compactly", () => {
    const at = (iso: string) => formatRelativeTime(iso, NOW);
    expect(at("2026-12-04T11:59:30Z")).toBe("just now");
    expect(at("2026-12-04T11:30:00Z")).toBe("30 min ago");
    expect(at("2026-12-04T09:00:00Z")).toBe("3 h ago");
    expect(at("2026-12-01T12:00:00Z")).toBe("3 days ago");
    expect(at("2026-12-03T12:00:00Z")).toBe("1 day ago");
    expect(at("2026-11-04T12:00:00Z")).toBe("1 mo ago");
    expect(at("2026-10-05T12:00:00Z")).toBe("2 mo ago");
    expect(at("2024-12-04T12:00:00Z")).toBe("2 yrs ago");
  });

  it("never goes negative for future timestamps", () => {
    expect(formatRelativeTime("2026-12-05T12:00:00Z", NOW)).toBe("just now");
  });
});
