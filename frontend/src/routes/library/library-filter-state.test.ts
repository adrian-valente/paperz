/** Unit tests for the library filter state → API query parameters and → URL search params. */
import {
  filtersToSearch,
  INITIAL_FILTERS,
  searchToFilters,
  toLibraryFilters,
  TYPE_FILTER_ALL,
  TYPE_FILTER_UNANALYZED,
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

  it("sends the type key server-side, but not the special values", () => {
    expect(toLibraryFilters(state({ type: "method" })).type).toBe("method");
    expect(toLibraryFilters(state({ type: TYPE_FILTER_ALL })).type).toBeUndefined();
    // "Not classified" cannot be expressed as a type key: filtered client-side instead.
    expect(toLibraryFilters(state({ type: TYPE_FILTER_UNANALYZED })).type).toBeUndefined();
  });

  it("maps the pool and label filters to pool_id / label_id", () => {
    const filters = toLibraryFilters(state({ poolId: "pool-1", labelId: "label-9" }));
    expect(filters.pool_id).toBe("pool-1");
    expect(filters.label_id).toBe("label-9");
    expect(toLibraryFilters(state()).pool_id).toBeUndefined();
    expect(toLibraryFilters(state()).label_id).toBeUndefined();
  });
});

describe("URL round-trip (filtersToSearch / searchToFilters)", () => {
  it("the initial state serializes to no search params", () => {
    expect(filtersToSearch(INITIAL_FILTERS)).toEqual({});
  });

  it("round-trips a full filter state through the search params", () => {
    const original = state({
      q: "attention",
      status: "ready",
      needsPdf: true,
      seed: "seed",
      type: "method",
      poolId: "pool-1",
      labelId: "label-9",
      yearFrom: "2016",
      yearTo: "2024",
      showUnexplored: true,
    });
    const search = filtersToSearch(original);
    expect(search).toEqual({
      q: "attention",
      status: "ready",
      needs_pdf: "true",
      seed: "seed",
      type: "method",
      pool_id: "pool-1",
      label_id: "label-9",
      year_from: "2016",
      year_to: "2024",
      show_unexplored: "true",
    });
    expect(searchToFilters(search)).toEqual(original);
  });

  it("round-trips the sprint-3 label filters alone", () => {
    const original = state({ poolId: "pool-2", labelId: "label-3", type: "review" });
    expect(searchToFilters(filtersToSearch(original))).toEqual(original);
  });

  it("ignores unknown or malformed search params", () => {
    const parsed = searchToFilters({ status: "not-a-status", seed: "nope", pool_id: 42, q: "" });
    expect(parsed.status).toBe("all");
    expect(parsed.seed).toBe("all");
    expect(parsed.poolId).toBe("all");
    expect(parsed.q).toBe("");
  });
});
