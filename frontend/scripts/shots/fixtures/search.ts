/**
 * Search: a hybrid result list over the library sample with one highlighted passage per paper.
 * The query itself is ignored beyond echoing it in the snippets.
 */

import type { components } from "../../../src/api/schema.d.ts";
import { get, type FixtureRoute } from "../lib/fixture.ts";
import { LIBRARY_ITEMS } from "./library.ts";

type SearchResult = components["schemas"]["SearchResult"];

function result(index: number, query: string): SearchResult {
  const paper = LIBRARY_ITEMS[index] ?? LIBRARY_ITEMS[0]!;
  return {
    paper,
    score: 0.92 - index * 0.07,
    matched_by: index % 2 === 0 ? ["fulltext", "semantic"] : ["semantic"],
    passages: [
      {
        kind: "chunk",
        chunk_id: `chunk-${index}`,
        page_from: 2 + index,
        page_to: 2 + index,
        snippet: [
          { text: "…we evaluate the effect of ", match: false },
          { text: query, match: true },
          { text: " across the benchmark suite and report consistent gains…", match: false },
        ],
      },
    ],
  };
}

export const routes: FixtureRoute[] = [
  get("/api/v1/search", ({ query }) => {
    const q = query.get("q") ?? "";
    const results = q === "" ? [] : [0, 1, 2, 3, 4, 5].map((index) => result(index, q));
    return { results, total: results.length, mode_used: "hybrid", limit: 20, offset: 0, degraded: null };
  }),
];
