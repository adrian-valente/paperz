/**
 * Shared test doubles for the T46 search-UI tests: fixture factories for `GET /api/v1/search`
 * payloads plus an installer for the search endpoint on the shared `mockApi` (from
 * `components/papers/test-mocks`). Every test file wires the mock with:
 *
 *   vi.mock("@/lib/api", async () => {
 *     const { mockApi } = await import("@/components/papers/test-mocks");
 *     return { api: mockApi };
 *   });
 *
 * `installSearchApi` must run **after** `installFakeBackend` (it delegates the non-search paths
 * to the implementation already installed on `mockApi.GET`).
 */

import type { components } from "@/api/schema";
import { fail, makeListItem, mockApi, ok } from "@/components/papers/test-mocks";

type SearchResponse = components["schemas"]["SearchResponse"];
type SearchResult = components["schemas"]["SearchResult"];
type SearchPassage = components["schemas"]["SearchPassage"];

export type { SearchPassage, SearchResponse, SearchResult };

export function makePassage(overrides: Partial<SearchPassage> = {}): SearchPassage {
  return {
    kind: "chunk",
    chunk_id: "chunk-1",
    annotation_id: null,
    page_from: 4,
    page_to: 5,
    snippet: [
      { text: "We show that ", match: false },
      { text: "attention", match: true },
      { text: " is all you need.", match: false },
    ],
    author: null,
    color: null,
    ...overrides,
  };
}

export function makeResult(overrides: Partial<SearchResult> = {}): SearchResult {
  return {
    paper: makeListItem({
      id: "paper-1",
      title: "Attention Is All You Need",
      authors: [
        { id: "a1", name: "Ashish Vaswani" },
        { id: "a2", name: "Noam Shazeer" },
        { id: "a3", name: "Niki Parmar" },
        { id: "a4", name: "Jakob Uszkoreit" },
      ],
      year: 2017,
      venue: "NeurIPS",
      primary_type: { key: "method", name: "Method / tool / algorithm" },
      labels: [{ label_id: "label-1", name: "Transformers", pool_id: "pool-1" }],
    }),
    score: 0.0328,
    matched_by: ["fulltext", "semantic"],
    passages: [makePassage()],
    ...overrides,
  };
}

export function makeSearchResponse(overrides: Partial<SearchResponse> = {}): SearchResponse {
  return {
    results: [makeResult()],
    total: 1,
    limit: 20,
    offset: 0,
    mode_used: "hybrid",
    degraded: null,
    ...overrides,
  };
}

export interface SearchDb {
  response: SearchResponse;
  /** When set, `GET /api/v1/search` fails with this status/detail (e.g. 503 for mode=semantic). */
  error?: { status: number; detail: unknown } | null;
  /** The query params of every `GET /api/v1/search` call, in order. */
  calls: Record<string, unknown>[];
}

interface CallOptions {
  params?: { path?: Record<string, string>; query?: Record<string, unknown> };
}

/**
 * Install the fake of `GET /api/v1/search` on `mockApi.GET`, delegating every other path to the
 * implementation installed before (the papers/labels fake backend). Unknown paths 404 so tests
 * notice missing fakes.
 */
export function installSearchApi(db: SearchDb): void {
  const base = mockApi.GET.getMockImplementation();
  mockApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    if (path === "/api/v1/search") {
      const query = options?.params?.query ?? {};
      db.calls.push(query);
      if (db.error != null) return Promise.resolve(fail(db.error.status, db.error.detail));
      return Promise.resolve(ok(db.response));
    }
    if (base != null) return base(path, options);
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
}

/** The query params of the last `GET /api/v1/search` call. */
export function lastSearchQuery(db: SearchDb): Record<string, unknown> {
  return db.calls[db.calls.length - 1] ?? {};
}
