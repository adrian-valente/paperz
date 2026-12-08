import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";

import { SegmentedControl } from "@/components/primitives/segmented-control";

type Segment = "all" | "background" | "unresolved";

function References({ onChange }: { onChange?: (value: Segment) => void }) {
  const [value, setValue] = useState<Segment>("all");
  return (
    <SegmentedControl<Segment>
      aria-label="Citation type"
      value={value}
      onValueChange={(next) => {
        setValue(next);
        onChange?.(next);
      }}
      options={[
        { value: "all", label: "All", count: 30 },
        { value: "background", label: "Background", count: 14 },
        { value: "unresolved", label: "Unresolved", count: 9 },
      ]}
    />
  );
}

describe("SegmentedControl", () => {
  it("shows the segments with their counts, the current one checked", () => {
    render(<References />);
    expect(screen.getByRole("radiogroup", { name: "Citation type" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "All 30" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: "Background 14" })).toHaveAttribute("aria-checked", "false");
  });

  it("selects by click and by arrow keys, never clearing the choice", async () => {
    const onChange = vi.fn();
    render(<References onChange={onChange} />);
    await userEvent.click(screen.getByRole("radio", { name: "Unresolved 9" }));
    expect(onChange).toHaveBeenLastCalledWith("unresolved");
    expect(screen.getByRole("radio", { name: "Unresolved 9" })).toHaveAttribute("aria-checked", "true");

    // Clicking the chosen segment again keeps it.
    await userEvent.click(screen.getByRole("radio", { name: "Unresolved 9" }));
    expect(screen.getByRole("radio", { name: "Unresolved 9" })).toHaveAttribute("aria-checked", "true");

    await userEvent.keyboard("{ArrowLeft}{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("background");
  });
});
