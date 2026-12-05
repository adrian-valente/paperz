/** Unit tests for the library filter state → API query parameters and → URL search params.
 * R4: no status / needs-PDF / unexplored / pool state anymore; their old URL params are
 * ignored when present. */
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
  it("maps the initial state to no filters (the API's default scope applies)", () => {
    expect(toLibraryFilters(state())).toEqual({
      q: undefined,
      is_seed: undefined,
      type: undefined,
      label_id: undefined,
      year_from: undefined,
      year_to: undefined,
    });
  });

  it("trims and drops an empty search", () => {
    expect(toLibraryFilters(state({ q: "  attention  " })).q).toBe("attention");
    expect(toLibraryFilters(state({ q: "   " })).q).toBeUndefined();
  });

  it("sends the free-form search as q unchanged (multi-term, quoted phrases)", () => {
    expect(toLibraryFilters(state({ q: 'vaswani 2017 "bitter lesson"' })).q).toBe(
      'vaswani 2017 "bitter lesson"',
    );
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

  it("sends the label filter as label_id, without a pool", () => {
    const filters = toLibraryFilters(state({ labelId: "label-9" }));
    expect(filters.label_id).toBe("label-9");
    expect(filters.pool_id).toBeUndefined();
    expect(toLibraryFilters(state()).label_id).toBeUndefined();
  });

  it("never sends the removed controls' parameters", () => {
    const filters = toLibraryFilters(state({ q: "x" }));
    expect(filters.status).toBeUndefined();
    expect(filters.pdf_status).toBeUndefined();
    expect(filters.pool_id).toBeUndefined();
  });
});

describe("URL round-trip (filtersToSearch / searchToFilters)", () => {
  it("the initial state serializes to no search params", () => {
    expect(filtersToSearch(INITIAL_FILTERS)).toEqual({});
  });

  it("round-trips a full filter state through the search params", () => {
    const original = state({
      q: "attention",
      seed: "seed",
      type: "method",
      labelId: "label-9",
      yearFrom: "2016",
      yearTo: "2024",
    });
    const search = filtersToSearch(original);
    expect(search).toEqual({
      q: "attention",
      seed: "seed",
      type: "method",
      label_id: "label-9",
      year_from: "2016",
      year_to: "2024",
    });
    expect(searchToFilters(search)).toEqual(original);
  });

  it("round-trips the label filter alone (no pool_id)", () => {
    const original = state({ labelId: "label-3", type: "review" });
    expect(searchToFilters(filtersToSearch(original))).toEqual(original);
  });

  it("ignores the removed controls' params when present in the URL", () => {
    const parsed = searchToFilters({
      status: "ready",
      needs_pdf: "true",
      show_unexplored: "true",
      pool_id: "pool-1",
      label_id: "label-7",
      q: "attention",
    });
    expect(parsed).toEqual(state({ labelId: "label-7", q: "attention" }));
    // …and they are not written back.
    expect(filtersToSearch(parsed)).toEqual({ q: "attention", label_id: "label-7" });
  });

  it("ignores unknown or malformed search params", () => {
    const parsed = searchToFilters({ seed: "nope", label_id: 42, q: "", type: "" });
    expect(parsed.seed).toBe("all");
    expect(parsed.labelId).toBe("all");
    expect(parsed.q).toBe("");
    expect(parsed.type).toBe(TYPE_FILTER_ALL);
  });
});
