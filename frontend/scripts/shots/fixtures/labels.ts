/**
 * Label pools and labels (Topics, Methods, My labels), the label pages and review status.
 * Labels come from the real sample; their ids are stable so library rows and papers can point
 * at them (`labelByName`).
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { LABEL_POOLS, LIBRARY_ROWS } from "./sample-data.ts";

type LabelOut = components["schemas"]["LabelOut"];
type LabelPoolOut = components["schemas"]["LabelPoolOut"];

export const POOLS: LabelPoolOut[] = LABEL_POOLS.map(({ pool, labels }, index) => ({
  id: uuid(0x1a, index + 1),
  name: pool,
  description: pool === "My labels" ? "Labels you add by hand." : `${pool} found across the library.`,
  auto_label: pool !== "My labels",
  max_labels_per_paper: 3,
  label_count: labels.length,
  created_at: daysAgo(40),
  updated_at: daysAgo(2),
  version: 1,
}));

/** Every label name of the sample and of the library rows, assigned to a pool. */
function buildLabels(): LabelOut[] {
  const byName = new Map<string, LabelOut>();
  const add = (name: string, poolIndex: number): void => {
    if (byName.has(name)) return;
    const pool = POOLS[poolIndex] ?? POOLS[0]!;
    byName.set(name, {
      id: uuid(0x1b, byName.size + 1),
      name,
      pool_id: pool.id,
      aliases: [],
      created_by: pool.name === "My labels" ? "user" : "llm",
      created_at: daysAgo(30 - (byName.size % 20)),
      updated_at: daysAgo(1),
      paper_count: 0,
    });
  };
  LABEL_POOLS.forEach(({ labels }, poolIndex) => labels.forEach((name) => add(name, poolIndex)));
  for (const row of LIBRARY_ROWS) for (const name of row[9]) add(name, 0);
  for (const row of LIBRARY_ROWS) {
    for (const name of row[9]) {
      const label = byName.get(name);
      if (label !== undefined) label.paper_count = (label.paper_count ?? 0) + 1;
    }
  }
  return [...byName.values()];
}

export const LABELS: LabelOut[] = buildLabels();

export function labelByName(name: string): LabelOut {
  const label = LABELS.find((candidate) => candidate.name === name);
  if (label === undefined) throw new Error(`fixture label not found: ${name}`);
  return label;
}

export function poolOf(label: LabelOut): LabelPoolOut {
  return POOLS.find((pool) => pool.id === label.pool_id) ?? POOLS[0]!;
}

export const routes: FixtureRoute[] = [
  get("/api/v1/label-pools", () => ({ items: POOLS })),
  get("/api/v1/label-pools/{pool_id}/labels", ({ params }) => ({
    items: LABELS.filter((label) => label.pool_id === params.pool_id),
    next_cursor: null,
  })),
  get("/api/v1/labels/recent", ({ query }) => ({
    items: LABELS.slice(0, Number(query.get("limit") ?? 10)),
    next_cursor: null,
  })),
  get("/api/v1/labels/{label_id}", ({ params }) => {
    const label = LABELS.find((candidate) => candidate.id === params.label_id);
    return label === undefined ? reply.status(404) : { label, papers: [], next_cursor: null };
  }),
  get("/api/v1/labels/{label_id}/review", () => reply.status(404, "No review page yet")),
  get("/api/v1/labels/{label_id}/review/revisions", () => ({ items: [], next_cursor: null })),
  get("/api/v1/reviews/status", () => ({ labels_pending: 0, last_run: null, last_run_cost_usd: null })),
];
