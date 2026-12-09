import { activityView, activityViewSearch } from "@/components/queue/activity-view";
import { formatCount, formatLatency, formatShare } from "@/components/queue/usage-format";

describe("usage formatting", () => {
  it("formats counts, shares and latencies, with a dash when there is nothing", () => {
    expect(formatCount(1204)).toBe("1,204");
    expect(formatCount(null)).toBe("—");
    expect(formatShare(0.399)).toBe("40%");
    expect(formatShare(0)).toBe("0%");
    expect(formatShare(0.001)).toBe("< 1%");
    expect(formatShare(null)).toBe("—");
    expect(formatLatency(84.6)).toBe("85 ms");
    expect(formatLatency(1460)).toBe("1.5 s");
    expect(formatLatency(12_400)).toBe("12 s");
    expect(formatLatency(undefined)).toBe("—");
  });
});

describe("activity view", () => {
  it("reads ?view=usage for admins only and writes the default view as no param", () => {
    expect(activityView({ view: "usage" }, true)).toBe("usage");
    expect(activityView({ view: "usage" }, false)).toBe("queue");
    expect(activityView({}, true)).toBe("queue");
    expect(activityView({ view: "other" }, true)).toBe("queue");
    expect(activityViewSearch("usage")).toEqual({ view: "usage" });
    expect(activityViewSearch("queue")).toEqual({});
  });
});
