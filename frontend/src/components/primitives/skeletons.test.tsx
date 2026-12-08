import { render, screen } from "@testing-library/react";

import {
  SkeletonDisclosureGroup,
  SkeletonList,
  SkeletonPaperHeader,
} from "@/components/primitives/skeletons";

describe("skeletons", () => {
  it("announce loading and reserve fixed-height rows", () => {
    render(<SkeletonList rows={5} label="Loading papers" />);
    const region = screen.getByRole("status", { name: "Loading papers" });
    expect(region).toHaveAttribute("aria-busy", "true");
    expect(region.children).toHaveLength(5);
    for (const row of region.children) expect(row).toHaveClass("h-(--height-list-row)");
  });

  it("pulse only when motion is allowed", () => {
    render(<SkeletonPaperHeader />);
    expect(screen.getByRole("status", { name: "Loading paper" })).toHaveClass("motion-safe:animate-pulse");
  });

  it("draw a disclosure group of fixed-height rows", () => {
    render(<SkeletonDisclosureGroup rows={4} />);
    const region = screen.getByRole("status", { name: "Loading sections" });
    expect(region.querySelectorAll(".h-\\(--height-row\\)")).toHaveLength(4);
  });
});
