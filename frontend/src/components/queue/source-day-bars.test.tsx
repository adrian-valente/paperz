import { render, screen } from "@testing-library/react";

import { shortDay } from "@/components/admin/usage-range";
import { SourceDayBars } from "@/components/queue/SourceDayBars";

const DAYS = ["2026-12-05", "2026-12-06", "2026-12-07"];

describe("SourceDayBars", () => {
  it("draws one bar per day with requests, the problems stacked in amber, a tooltip per day", () => {
    const { container } = render(
      <SourceDayBars
        source="Semantic Scholar"
        days={DAYS}
        points={[
          { day: "2026-12-05", requests: 40, cache_hits: 10, errors: 2, rate_limited: 8 },
          { day: "2026-12-07", requests: 20, cache_hits: 0, errors: 0, rate_limited: 0 },
        ]}
      />,
    );
    const chart = screen.getByRole("img", {
      name: `Semantic Scholar: requests per day over 3 days, at most 40 on ${shortDay("2026-12-05")}`,
    });
    expect(chart.querySelectorAll("g")).toHaveLength(3);
    const titles = [...container.querySelectorAll("title")].map((title) => title.textContent);
    expect(titles[0]).toMatch(/: 40 requests, 10 from the cache, 2 errors, 8 rate-limited$/);
    expect(titles[1]).toMatch(/: no request$/);
    expect(titles[2]).toMatch(/: 20 requests$/);
    // The busiest day fills the height; its problems are a quarter of it, in amber.
    const [busiest, amber] = [...container.querySelectorAll("g")[0]!.querySelectorAll("rect")].slice(1);
    expect(Number(busiest!.getAttribute("height"))).toBeCloseTo(21);
    expect(amber).toHaveClass("fill-amber");
    expect(Number(amber!.getAttribute("height"))).toBeCloseTo(21 / 4);
  });

  it("says when there was no request", () => {
    render(<SourceDayBars source="arXiv" days={DAYS} points={[]} />);
    expect(screen.getByRole("img", { name: "arXiv: no request on these 3 days" })).toBeInTheDocument();
  });
});
