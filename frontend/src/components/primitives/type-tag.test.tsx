import { render, screen } from "@testing-library/react";

import { StaleDot, StatusDot } from "@/components/primitives/status-dot";
import { TypeTag } from "@/components/primitives/type-tag";
import { paperTypeTokenColor, shortPaperTypeLabel, TOKEN_PAPER_TYPES } from "@/components/primitives/paper-type-tokens";
import { DEFAULT_PAPER_TYPES } from "@/components/papers/paper-type-colors";

describe("TypeTag", () => {
  it("shows the type word with a dot in its token colour", () => {
    render(<TypeTag type={{ key: "method", name: "Method / tool / algorithm" }} />);
    const tag = screen.getByText("Method");
    expect(tag).toHaveAttribute("data-type-key", "method");
    const dot = tag.querySelector<HTMLElement>("[data-slot='type-dot']");
    expect(dot?.style.backgroundColor).toBe("var(--color-type-method)");
  });

  it("can show the full name", () => {
    render(<TypeTag type={{ key: "method", name: "Method / tool / algorithm" }} full />);
    expect(screen.getByText("Method / tool / algorithm")).toBeInTheDocument();
  });

  it("reads 'Not classified' with a hollow dot when there is no type", () => {
    render(<TypeTag type={null} />);
    const tag = screen.getByText("Not classified");
    expect(tag).toHaveAttribute("data-type-key", "none");
    expect(tag.querySelector<HTMLElement>("[data-slot='type-dot']")?.style.boxShadow).toContain(
      "var(--color-type-none)",
    );
  });

  it("adds the amber stale dot with an accessible label", () => {
    render(<TypeTag type={{ key: "review", name: "Review / survey" }} stale />);
    expect(screen.getByRole("img", { name: "An analysis output is out of date" })).toHaveAttribute(
      "data-tone",
      "amber",
    );
  });
});

describe("paper type tokens", () => {
  it("cover the seven default types with a token each", () => {
    expect([...TOKEN_PAPER_TYPES].sort()).toEqual(DEFAULT_PAPER_TYPES.map((type) => type.key).sort());
    expect(paperTypeTokenColor("theory")).toBe("var(--color-type-theory)");
    expect(paperTypeTokenColor("dataset")).not.toContain("var(");
  });

  it("shortens API names to the type word", () => {
    expect(shortPaperTypeLabel("observation", "Observation / new data")).toBe("Observation");
    expect(shortPaperTypeLabel("experiment", "Experiment")).toBe("Experiment");
    expect(shortPaperTypeLabel("lab_notebook", null)).toBe("Lab notebook");
  });
});

describe("StatusDot", () => {
  it("is decorative without a label and an image with one", () => {
    const { container } = render(<StatusDot tone="accent" />);
    expect(container.firstElementChild).toHaveAttribute("aria-hidden", "true");
    render(<StaleDot />);
    expect(screen.getByRole("img", { name: "Out of date" })).toHaveAttribute("title", "Out of date");
  });
});
