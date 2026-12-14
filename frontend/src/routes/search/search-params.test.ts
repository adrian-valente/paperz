/**
 * Unit tests for the search page's URL search params (`search-params.ts`): validation of every
 * param, the round-trip URL → state → URL (defaults omitted), and the mapping to the
 * `GET /api/v1/search` query params (`label` → `label_id`, `page` → `limit`/`offset`, …).
 */

import {
  SEARCH_PAGE_SIZE,
  searchToApiParams,
  searchToUrlParams,
  validateSearchPageSearch,
  type SearchPageSearch,
} from "@/routes/search/search-params";

describe("validateSearchPageSearch", () => {
  it("accepts every param with its type", () => {
    const state = validateSearchPageSearch({
      q: "attention or diffusion",
      mode: "semantic",
      scope: "all",
      type: "method",
      label: "label-1",
      yearFrom: "2016",
      yearTo: 2020,
      status: "ready",
      cites: "paper-9",
      citationType: "uses_data",
      page: "3",
    });
    expect(state).toEqual({
      q: "attention or diffusion",
      mode: "semantic",
      scope: "all",
      type: "method",
      label: "label-1",
      yearFrom: 2016,
      yearTo: 2020,
      status: "ready",
      cites: "paper-9",
      citationType: "uses_data",
      page: 3,
    });
  });

  it("drops invalid values: unknown mode/scope/status, non-integer or low page, empty strings", () => {
    const state = validateSearchPageSearch({
      q: "",
      mode: "magic",
      scope: "everything",
      yearFrom: "abc",
      yearTo: 20.5,
      status: "deleted",
      page: 0,
    });
    expect(state).toEqual({
      q: undefined,
      mode: undefined,
      scope: undefined,
      type: undefined,
      label: undefined,
      yearFrom: undefined,
      yearTo: undefined,
      status: undefined,
      cites: undefined,
      citationType: undefined,
      page: undefined,
    });
  });

  it("ignores a legacy pool/pool_id URL param (never an error)", () => {
    const state = validateSearchPageSearch({ q: "x", label: "label-1", pool: "pool-1", pool_id: "pool-1" });
    expect(state).toEqual({ q: "x", label: "label-1" });
    expect(searchToApiParams(state)).not.toHaveProperty("pool_id");
    expect(searchToUrlParams(state)).toEqual({ q: "x", label: "label-1" });
  });
});

describe("URL round-trip (searchToUrlParams → validateSearchPageSearch)", () => {
  it("keeps every non-default param and omits the defaults", () => {
    const state: SearchPageSearch = {
      q: "graph neural networks",
      mode: "fulltext",
      scope: "all",
      type: "review",
      label: "label-7",
      yearFrom: 2018,
      yearTo: 2024,
      status: "needs_pdf",
      cites: "paper-3",
      citationType: "builds_on",
      page: 2,
    };
    const url = searchToUrlParams(state);
    expect(url).toEqual(state);
    expect(validateSearchPageSearch(url)).toEqual(state);
  });

  it("omits mode=hybrid, scope=library, page=1 and an empty q, and they validate back to absent", () => {
    const url = searchToUrlParams({
      q: "x",
      mode: "hybrid",
      scope: "library",
      page: 1,
    });
    expect(url).toEqual({ q: "x" });
    expect(validateSearchPageSearch(url)).toEqual({ q: "x" });
    expect(searchToUrlParams({})).toEqual({});
    expect(validateSearchPageSearch({})).toEqual({});
  });
});

describe("searchToApiParams (URL state → GET /api/v1/search query)", () => {
  it("maps the URL names to the API names and page to limit/offset", () => {
    const params = searchToApiParams({
      q: "attention",
      mode: "fulltext",
      scope: "all",
      type: "method",
      label: "label-1",
      yearFrom: 2016,
      yearTo: 2020,
      status: "ready",
      cites: "paper-9",
      citationType: "uses_data",
      page: 3,
    });
    expect(params).toEqual({
      q: "attention",
      mode: "fulltext",
      scope: "all",
      type: "method",
      label_id: "label-1",
      year_from: 2016,
      year_to: 2020,
      status: "ready",
      cites: "paper-9",
      citation_type: "uses_data",
      limit: SEARCH_PAGE_SIZE,
      offset: 2 * SEARCH_PAGE_SIZE,
    });
  });

  it("defaults to page 1 (offset 0) and passes an empty q through (the hook disables it)", () => {
    expect(searchToApiParams({})).toEqual({
      q: "",
      limit: SEARCH_PAGE_SIZE,
      offset: 0,
    });
    expect(searchToApiParams({ q: "x", page: 1 }).offset).toBe(0);
  });
});
