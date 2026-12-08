import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { FilterPill } from "@/components/primitives/filter-pill";
import { installDomStubs } from "@/components/papers/test-mocks";

beforeAll(() => {
  installDomStubs();
});

describe("FilterPill", () => {
  it("opens its picker from an inactive pill", async () => {
    render(
      <FilterPill label="Type">
        <button type="button">Method</button>
      </FilterPill>,
    );
    const pill = screen.getByRole("button", { name: "Type" });
    expect(pill).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(pill);
    expect(pill).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByRole("button", { name: "Method" })).toBeInTheDocument();
  });

  it("shows an active filter with its value and a remove button", async () => {
    const onClear = vi.fn();
    render(
      <FilterPill label="Origin" value="Seeds" onClear={onClear}>
        <button type="button">Explored</button>
      </FilterPill>,
    );
    const group = screen.getByRole("group", { name: "Origin filter" });
    expect(group).toHaveTextContent("Origin: Seeds");
    await userEvent.click(screen.getByRole("button", { name: "Origin: Seeds" }));
    expect(await screen.findByRole("button", { name: "Explored" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove Origin filter" }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it("is a plain button without a picker", async () => {
    const onClick = vi.fn();
    render(<FilterPill label="Seeds" onClick={onClick} />);
    const pill = screen.getByRole("button", { name: "Seeds" });
    expect(pill).not.toHaveAttribute("aria-expanded");
    await userEvent.click(pill);
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});
