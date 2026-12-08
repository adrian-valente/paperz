/** Unit tests for the library filter state → API query parameters and → URL search params.
 * R4: no status / needs-PDF / unexplored / pool state anymore; their old URL params are
 * ignored when present. Sprint 5 (U2): valid years only, the view (title and preset count),
 * the sort vocabulary. F1: the seeds are the default origin (no param), `seed=all` widens,
 * the legacy `seed=seed` reads as the default; a label's count follows the origin. */
import type { LibraryCounts } from "@/lib/use-library-counts";
import {
  clearFilters,
  filtersToSearch,
  hasActiveFilters,
  hasNarrowingFilters,
  INITIAL_FILTERS,
  isLegacySeedSearch,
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
  it("maps the initial state to the seeds only (the API's default scope applies)", () => {
    expect(INITIAL_FILTERS.seed).toBe("seed");
    expect(toLibraryFilters(state())).toEqual({
      q: undefined,
      is_seed: true,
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
      seed: "all",
      type: "method",
      labelId: "label-9",
      yearFrom: "2016",
      yearTo: "2024",
    });
    const search = filtersToSearch(original);
    expect(search).toEqual({
      q: "attention",
      seed: "all",
      type: "method",
      label_id: "label-9",
      year_from: 2016,
      year_to: 2024,
    });
    expect(searchToFilters(search)).toEqual(original);
  });

  it("writes the origin only when it is not the seeds; reads the legacy seed=seed as the seeds", () => {
    expect(filtersToSearch(state({ seed: "seed" }))).toEqual({});
    expect(filtersToSearch(state({ seed: "explored" }))).toEqual({ seed: "explored" });
    expect(filtersToSearch(state({ seed: "all" }))).toEqual({ seed: "all" });
    expect(searchToFilters({ seed: "explored" }).seed).toBe("explored");
    expect(searchToFilters({ seed: "all" }).seed).toBe("all");
    expect(searchToFilters({}).seed).toBe("seed");
    expect(searchToFilters({ seed: "seed" })).toEqual(INITIAL_FILTERS);
    expect(isLegacySeedSearch({ seed: "seed" })).toBe(true);
    expect(isLegacySeedSearch({ seed: "all" })).toBe(false);
    expect(isLegacySeedSearch({})).toBe(false);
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
    const parsed = searchToFilters({ seed: "nope", label_id: 42, q: "", type: "", sort: "chaos" });
    expect(parsed.seed).toBe("seed");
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
    expect(libraryView(state())).toEqual({ kind: "seeds", presetCount: { kind: "seeds" } });
    expect(libraryView(state({ seed: "all" }))).toEqual({ kind: "all", presetCount: { kind: "all" } });
    expect(libraryView(state({ seed: "explored" }))).toEqual({
      kind: "explored",
      presetCount: { kind: "explored" },
    });
    expect(libraryView(state({ labelId: "l-1" }))).toEqual({
      kind: "label",
      presetCount: { kind: "label", labelId: "l-1", origin: "seed" },
    });
    expect(libraryView(state({ labelId: "l-1", seed: "all" }))).toEqual({
      kind: "label",
      presetCount: { kind: "label", labelId: "l-1", origin: "all" },
    });
  });

  it("has no preset count once another filter narrows the view", () => {
    expect(libraryView(state({ q: "x" })).presetCount).toBeNull();
    expect(libraryView(state({ type: "method" })).presetCount).toBeNull();
    expect(libraryView(state({ yearFrom: "2016" })).presetCount).toBeNull();
    // A label narrowed further is still named after the label.
    expect(libraryView(state({ labelId: "l-1", q: "x" }))).toEqual({ kind: "label", presetCount: null });
    // A half-typed year narrows nothing.
    expect(libraryView(state({ yearFrom: "20" })).presetCount).toEqual({ kind: "seeds" });
  });

  it("reads each view's count; a label's follows the origin", () => {
    const counts: LibraryCounts = {
      all: 452,
      seeds: 41,
      explored: 411,
      needs_pdf: 37,
      labels: { "l-1": 12 },
      label_seeds: { "l-1": 3 },
    };
    expect(presetCountValue(counts, { kind: "all" })).toBe(452);
    expect(presetCountValue(counts, { kind: "seeds" })).toBe(41);
    expect(presetCountValue(counts, { kind: "explored" })).toBe(411);
    expect(presetCountValue(counts, { kind: "label", labelId: "l-1", origin: "seed" })).toBe(3);
    expect(presetCountValue(counts, { kind: "label", labelId: "l-1", origin: "explored" })).toBe(9);
    expect(presetCountValue(counts, { kind: "label", labelId: "l-1", origin: "all" })).toBe(12);
    expect(presetCountValue(counts, { kind: "label", labelId: "missing", origin: "seed" })).toBe(0);
  });

  it("knows when filters are active and clears them (back to the seeds), keeping the sort", () => {
    expect(hasActiveFilters(state())).toBe(false);
    expect(hasActiveFilters(state({ q: "  " }))).toBe(false);
    expect(hasActiveFilters(state({ seed: "all" }))).toBe(true);
    expect(hasNarrowingFilters(state({ seed: "all" }))).toBe(false);
    expect(hasActiveFilters(state({ type: TYPE_FILTER_UNANALYZED }))).toBe(true);
    expect(hasNarrowingFilters(state({ labelId: "l" }))).toBe(true);
    expect(hasActiveFilters(state({ yearTo: "2020" }))).toBe(true);
    expect(clearFilters(state({ q: "x", seed: "all", labelId: "l" }))).toEqual(INITIAL_FILTERS);
  });

  it("labels a year range", () => {
    expect(yearRangeLabel("2016", "2024")).toBe("2016–2024");
    expect(yearRangeLabel("2016", "2016")).toBe("2016");
    expect(yearRangeLabel("2016", "")).toBe("2016 and later");
    expect(yearRangeLabel("", "2024")).toBe("Until 2024");
    expect(yearRangeLabel("20", "")).toBeNull();
  });
});
