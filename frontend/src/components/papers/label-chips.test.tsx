import { render, screen, within } from "@testing-library/react";

import { LabelChips } from "@/components/papers/label-chips";

const chip = (label_id: string, name: string) => ({ label_id, name, pool_id: "pool" });

const CHIPS = [
  chip("a", "Attention"),
  chip("b", "Diffusion"),
  chip("c", "Graphs"),
  chip("d", "Robustness"),
];

function names(): string[] {
  return within(screen.getByTestId("label-chips"))
    .getAllByTitle(/\(label\)$/)
    .map((el) => el.textContent ?? "");
}

describe("LabelChips", () => {
  it("shows the first chips in order, then +N", () => {
    render(<LabelChips chips={CHIPS} max={3} />);
    expect(names()).toEqual(["Attention", "Diffusion", "Graphs"]);
    expect(screen.getByText("+1")).toBeInTheDocument();
  });

  it("puts the active label filter first so it is never hidden behind +N", () => {
    render(<LabelChips chips={CHIPS} max={3} priorityLabelId="d" />);
    expect(names()).toEqual(["Robustness", "Attention", "Diffusion"]);
    expect(screen.getByText("+1")).toBeInTheDocument();
  });

  it("ignores a priority label the paper does not carry", () => {
    render(<LabelChips chips={CHIPS} max={3} priorityLabelId="zzz" />);
    expect(names()).toEqual(["Attention", "Diffusion", "Graphs"]);
  });
});
