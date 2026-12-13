/** Unit tests for the library filter state → API query parameters, → URL search params, and
 * the view (title and preset count). */
import type { LibraryCounts } from "@/lib/use-library-counts";
import {
  clearFilters,
  filtersToSearch,
  hasActiveFilters,
  hasNarrowingFilters,
  INITIAL_FILTERS,
  libraryView,
  parseYear,
  presetCountValue,
  searchToFilters,
  toLibraryFilters,
  TYPE_FILTER_ALL,
  TYPE_FILTER_UNANALYZED,
  yearRangeLabel,
  type LibraryFilterState,
} from "@/routes/library/library-filter-state";

function state(overrides: Partial<LibraryFilterState> = {}): LibraryFilterState {
  return { ...INITIAL_FILTERS, ...overrides };
}

describe("toLibraryFilters", () => {
  it("maps the initial state to no extra parameters (the list is library-only server-side)", () => {
    expect(toLibraryFilters(state())).toEqual({
      q: undefined,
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

  it("parses the year range and ignores non-numeric input", () => {
    const filters = toLibraryFilters(state({ yearFrom: "2016", yearTo: "2024" }));
    expect(filters.year_from).toBe(2016);
    expect(filters.year_to).toBe(2024);
    expect(toLibraryFilters(state({ yearFrom: "abc" })).year_from).toBeUndefined();
  });

  it("sends only the years the API accepts (four digits, 1000–3000)", () => {
    expect(parseYear("20")).toBeUndefined();
    expect(parseYear("0999")).toBeUndefined();
    expect(parseYear("3001")).toBeUndefined();
    expect(parseYear(" 1989 ")).toBe(1989);
    expect(toLibraryFilters(state({ yearFrom: "201" })).year_from).toBeUndefined();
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

  it("never sends the status, pdf_status or pool_id parameters", () => {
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
      type: "method",
      labelId: "label-9",
      yearFrom: "2016",
      yearTo: "2024",
    });
    const search = filtersToSearch(original);
    expect(search).toEqual({
      q: "attention",
      type: "method",
      label_id: "label-9",
      year_from: 2016,
      year_to: 2024,
    });
    expect(searchToFilters(search)).toEqual(original);
  });

  it("round-trips the label filter alone (no pool_id)", () => {
    const original = state({ labelId: "label-3", type: "review" });
    expect(searchToFilters(filtersToSearch(original))).toEqual(original);
  });

  it("ignores the status, needs_pdf and pool_id params in the URL", () => {
    const parsed = searchToFilters({
      status: "ready",
      needs_pdf: "true",
      pool_id: "pool-1",
      label_id: "label-7",
      q: "attention",
    });
    expect(parsed).toEqual(state({ labelId: "label-7", q: "attention" }));
    // …and they are not written back.
    expect(filtersToSearch(parsed)).toEqual({ q: "attention", label_id: "label-7" });
  });

  it("ignores unknown or malformed search params", () => {
    // Params from before the library model (the old origin/seed filters) are ignored too.
    expect(searchToFilters({ seed: "all", origin: "explored" })).toEqual(INITIAL_FILTERS);
    const parsed = searchToFilters({ label_id: 42, q: "", type: "", sort: "chaos" });
    expect(parsed.labelId).toBe("all");
    expect(parsed.q).toBe("");
    expect(parsed.type).toBe(TYPE_FILTER_ALL);
    expect(parsed.sort).toBe("recent");
  });

  it("reads the numbers the router parses from the URL (years, a numeric q)", () => {
    expect(searchToFilters({ q: 2017, year_from: 2016, year_to: 2024 })).toEqual(
      state({ q: "2017", yearFrom: "2016", yearTo: "2024" }),
    );
  });

  it("drops invalid years and the default sort from the URL", () => {
    expect(filtersToSearch(state({ yearFrom: "20", yearTo: "2024", sort: "recent" }))).toEqual({ year_to: 2024 });
  });
});

describe("the view", () => {
  it("counts the presets and one label with the counts API", () => {
    expect(libraryView(state())).toEqual({ kind: "all", presetCount: { kind: "all" } });
    expect(libraryView(state({ labelId: "l-1" }))).toEqual({
      kind: "label",
      presetCount: { kind: "label", labelId: "l-1" },
    });
  });

  it("has no preset count once another filter narrows the view", () => {
    expect(libraryView(state({ q: "x" })).presetCount).toBeNull();
    expect(libraryView(state({ type: "method" })).presetCount).toBeNull();
    expect(libraryView(state({ yearFrom: "2016" })).presetCount).toBeNull();
    // A label narrowed further is still named after the label.
    expect(libraryView(state({ labelId: "l-1", q: "x" }))).toEqual({ kind: "label", presetCount: null });
    // A half-typed year narrows nothing.
    expect(libraryView(state({ yearFrom: "20" })).presetCount).toEqual({ kind: "all" });
  });

  it("reads each view's count", () => {
    const counts: LibraryCounts = {
      all: 452,
      needs_pdf: 37,
      labels: { "l-1": 12 },
    };
    expect(presetCountValue(counts, { kind: "all" })).toBe(452);
    expect(presetCountValue(counts, { kind: "label", labelId: "l-1" })).toBe(12);
    expect(presetCountValue(counts, { kind: "label", labelId: "missing" })).toBe(0);
  });

  it("knows when filters are active and clears them, keeping the sort", () => {
    expect(hasActiveFilters(state())).toBe(false);
    expect(hasActiveFilters(state({ q: "  " }))).toBe(false);
    expect(hasNarrowingFilters(state())).toBe(false);
    expect(hasActiveFilters(state({ type: TYPE_FILTER_UNANALYZED }))).toBe(true);
    expect(hasNarrowingFilters(state({ labelId: "l" }))).toBe(true);
    expect(hasActiveFilters(state({ yearTo: "2020" }))).toBe(true);
    expect(clearFilters(state({ q: "x", labelId: "l" }))).toEqual(INITIAL_FILTERS);
  });

  it("labels a year range", () => {
    expect(yearRangeLabel("2016", "2024")).toBe("2016–2024");
    expect(yearRangeLabel("2016", "2016")).toBe("2016");
    expect(yearRangeLabel("2016", "")).toBe("2016 and later");
    expect(yearRangeLabel("", "2024")).toBe("Until 2024");
    expect(yearRangeLabel("20", "")).toBeNull();
  });
});
