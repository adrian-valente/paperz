/** Unit tests for the library filter state → API query parameter conversion. */
import {
  INITIAL_FILTERS,
  toLibraryFilters,
  type LibraryFilterState,
} from "@/routes/library/library-filter-state";

function state(overrides: Partial<LibraryFilterState> = {}): LibraryFilterState {
  return { ...INITIAL_FILTERS, ...overrides };
}

describe("toLibraryFilters", () => {
  it("maps the initial state to no filters (unexplored stubs hidden by default)", () => {
    expect(toLibraryFilters(state())).toEqual({
      q: undefined,
      status: undefined,
      is_seed: undefined,
      year_from: undefined,
      year_to: undefined,
      show_unexplored: undefined,
    });
  });

  it("maps the unexplored toggle to show_unexplored=true", () => {
    expect(toLibraryFilters(state({ showUnexplored: true })).show_unexplored).toBe(true);
    expect(toLibraryFilters(state({ showUnexplored: false })).show_unexplored).toBeUndefined();
  });

  it("trims and drops an empty search", () => {
    expect(toLibraryFilters(state({ q: "  attention  " })).q).toBe("attention");
    expect(toLibraryFilters(state({ q: "   " })).q).toBeUndefined();
  });

  it("maps the status select", () => {
    expect(toLibraryFilters(state({ status: "ready" })).status).toBe("ready");
  });

  it("the needs-PDF toggle forces status=needs_pdf", () => {
    expect(toLibraryFilters(state({ needsPdf: true, status: "ready" })).status).toBe("needs_pdf");
  });

  it("maps seeds vs. explored to is_seed", () => {
    expect(toLibraryFilters(state({ seed: "seed" })).is_seed).toBe(true);
    expect(toLibraryFilters(state({ seed: "explored" })).is_seed).toBe(false);
    expect(toLibraryFilters(state({ seed: "all" })).is_seed).toBeUndefined();
  });

  it("parses the year range and ignores non-numeric input", () => {
    const filters = toLibraryFilters(state({ yearFrom: "2016", yearTo: "2024" }));
    expect(filters.year_from).toBe(2016);
    expect(filters.year_to).toBe(2024);
    expect(toLibraryFilters(state({ yearFrom: "abc" })).year_from).toBeUndefined();
  });
});
