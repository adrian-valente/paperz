/**
 * Search. `q=harness` answers slide 07: Freehand first (seed, two labels) with three passages —
 * two PDF chunks with the citation sentences of the sample and the admin's highlight — then, when
 * the scope includes references, Freehand's references that are not in the library (title-only
 * stubs). Any other query answers the library sample with one passage each echoing the query;
 * `q=zzqxwvut` (or any query with "nothing") finds nothing; `q=degraded` answers with the
 * degraded notice (the meaning part was unavailable).
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { ADMIN } from "./auth.ts";
import { LIBRARY_ITEMS } from "./library.ts";
import { FREEHAND_ID } from "./papers.ts";
import { FREEHAND } from "./sample-data.ts";

type SearchResult = components["schemas"]["SearchResult"];
type SearchResponse = components["schemas"]["SearchResponse"];
type PaperListItem = components["schemas"]["PaperListItem"];
type SnippetSegment = components["schemas"]["SnippetSegment"];

/** Marks every case-insensitive occurrence of a word starting with `term`, like the API. */
function mark(text: string, term: string): SnippetSegment[] {
  const pattern = new RegExp(`\\b${term}\\w*`, "gi");
  const segments: SnippetSegment[] = [];
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) segments.push({ text: text.slice(last, match.index), match: false });
    segments.push({ text: match[0], match: true });
    last = match.index + match[0].length;
  }
  if (last < text.length) segments.push({ text: text.slice(last), match: false });
  return segments;
}

const FREEHAND_ITEM: PaperListItem = LIBRARY_ITEMS.find((item) => item.title === FREEHAND.title) ?? {
  ...LIBRARY_ITEMS[0]!,
  id: FREEHAND_ID,
  title: FREEHAND.title,
};

function freehandResult(): SearchResult {
  const contexts = FREEHAND.referenceSample.map((reference) => reference.context);
  const zhang = contexts.find((context) => context.startsWith("Zhang")) ?? contexts[0]!;
  const li = contexts.find((context) => context.startsWith("Li et al.")) ?? contexts[1]!;
  return {
    paper: { ...FREEHAND_ITEM, id: FREEHAND_ID },
    score: 0.94,
    matched_by: ["fulltext", "semantic"],
    passages: [
      { kind: "chunk", chunk_id: "chunk-fh-1", page_from: 2, page_to: 2, snippet: mark(zhang, "harness") },
      { kind: "chunk", chunk_id: "chunk-fh-2", page_from: 2, page_to: 2, snippet: mark(li, "harness") },
      {
        kind: "annotation",
        annotation_id: uuid(0xf0, 1),
        page_from: 1,
        page_to: 1,
        color: "yellow",
        author: { id: ADMIN.id, name: ADMIN.name },
        snippet: mark("We introduce Freehand, a general-purpose harness built on one rule: give the model a shell, its own memory, and a meter", "harness"),
      },
    ],
  };
}

/** Freehand's references outside the library: title-only stubs, as `scope=all` finds them. */
function referenceResults(): SearchResult[] {
  return FREEHAND.referenceSample
    .filter((reference) => /harness/i.test(reference.title))
    .map((reference, index) => ({
      paper: {
        id: uuid(0x95, index + 1),
        title: reference.title,
        year: reference.year,
        venue: null,
        authors: [],
        citation_key: null,
        created_at: daysAgo(2),
        is_seed: false,
        min_depth: 1,
        status: "queued",
        pdf_status: "unknown",
        primary_type: null,
        labels: [],
      },
      score: 0.7 - index * 0.05,
      matched_by: index % 2 === 0 ? ["fulltext", "semantic"] : ["fulltext"],
      passages: [],
    }));
}

function libraryResult(index: number, query: string): SearchResult {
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
        page_to: index % 3 === 0 ? 3 + index : 2 + index,
        snippet: [
          { text: "…we evaluate the effect of ", match: false },
          { text: query, match: true },
          { text: " across the benchmark suite and report consistent gains over the strongest baselines…", match: false },
        ],
      },
    ],
  };
}

function respond(results: SearchResult[], total: number, query: URLSearchParams, degraded: string | null = null): SearchResponse {
  const mode = query.get("mode");
  return {
    results,
    total,
    mode_used: degraded != null ? "fulltext" : mode === "fulltext" || mode === "semantic" ? mode : "hybrid",
    limit: 20,
    offset: Number(query.get("offset") ?? 0),
    degraded,
  };
}

export const routes: FixtureRoute[] = [
  get("/api/v1/search", ({ query }) => {
    const q = (query.get("q") ?? "").trim();
    if (q === "" || q === "zzqxwvut" || q.includes("nothing")) return respond([], 0, query);
    if (q.toLowerCase() === "harness") {
      const results = [freehandResult(), ...(query.get("scope") === "all" ? referenceResults() : [])];
      return respond(results, results.length, query);
    }
    const results = [0, 1, 2, 3, 4, 5].map((index) => libraryResult(index, q));
    if (q === "degraded") {
      // The meaning part was unavailable: every result matched by text only.
      const textOnly = results.map((result) => ({ ...result, matched_by: ["fulltext" as const] }));
      return respond(textOnly, textOnly.length, query, "the query embedding timed out after 2 s");
    }
    return respond(results, results.length, query);
  }),
];
