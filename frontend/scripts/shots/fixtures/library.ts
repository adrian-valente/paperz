/**
 * The library list (`GET /papers`): the 30 real sample rows, newest first, with the list filters
 * of the library page applied (seed, status, PDF, type, label, year, text). `libraryItems(n)`
 * repeats them for scale tests (virtualization).
 *
 * Sprint 5 (U2): `GET /papers/counts` (the header and sidebar counts of slide 02), the two live
 * rows of slide 02 added today (`LIVE_ITEMS`, illustrative, as on the slide) with the stream
 * event that names the running sub-step, an empty library, and "last searched" on the needs-PDF
 * rows.
 *
 * F1: the library lists the seeds by default, so today's two live rows are seeds you just added
 * (still processing); the counts carry `label_seeds` (the sample's seeds per label), and
 * `NO_SEED_LABEL_ID` is a label only explored papers carry (its seeds view is empty).
 *
 * Follow-up S1: `GET /papers` honours `sort` (recently added, year either way, title, first
 * author) with the API's rules, through the app's own sort keys.
 */

import type { components } from "../../../src/api/schema.d.ts";
import type { Action } from "../lib/actions.ts";
import { compareByAuthor, compareSortText, familyName } from "../../../src/routes/library/sort-keys.ts";
import { daysAgo, get, NOW, uuid, type FixtureRoute } from "../lib/fixture.ts";
import type { ScriptedEvent } from "../lib/sse.ts";
import { labelByName } from "./labels.ts";
import { LIBRARY_ROWS, PAPER_TYPES, type SampleRow } from "./sample-data.ts";

type PaperListItem = components["schemas"]["PaperListItem"];
type PaperStatus = components["schemas"]["PaperStatus"];
type PdfStatus = components["schemas"]["PdfStatus"];

const typeName = (key: string): string => PAPER_TYPES.find((type) => type.key === key)?.name ?? key;

/** Spread the rows' "added" over the day, newest first, so "Today" groups look real. */
function addedAt(day: string, index: number): string {
  const today = NOW.slice(0, 10);
  const hour = day === today ? 9 - index : 18 - (index % 9);
  return `${day}T${String(Math.max(0, hour)).padStart(2, "0")}:${String((index * 7) % 60).padStart(2, "0")}:00Z`;
}

export function listItem(row: SampleRow, index: number, id = uuid(0xb0, index + 1)): PaperListItem {
  const [title, year, venue, authors, authorCount, type, seed, status, pdf, labels, added, citedBy] = row;
  // The API lists every author; the sample kept the first three names, the rest get placeholders
  // (only the count shows: "+366").
  const allAuthors = Array.from({ length: Math.max(authorCount, authors.length) }, (_, position) => ({
    id: uuid(0xc0, index * 1000 + position + 1),
    name: authors[position] ?? `Author ${position + 1}`,
  }));
  return {
    id,
    title,
    year,
    venue,
    authors: allAuthors,
    citation_key: `${(authors[0] ?? "anon").split(" ").pop()?.toLowerCase() ?? "anon"}${year ?? ""}`,
    created_at: addedAt(added, index),
    is_seed: seed,
    min_depth: seed ? 0 : 1,
    status: status as PaperStatus,
    pdf_status: pdf as PdfStatus,
    primary_type: type === null ? null : { key: type, name: typeName(type) },
    citing_count: citedBy,
    pdf_searched_at: status === "needs_pdf" ? daysAgo(2 + (index % 3) + 0.2) : null,
    labels: labels.map((name) => {
      const label = labelByName(name);
      return { label_id: label.id, name: label.name, pool_id: label.pool_id };
    }),
  };
}

export const LIBRARY_ITEMS: PaperListItem[] = LIBRARY_ROWS.map((row, index) => listItem(row, index));

/** `count` rows (the sample repeated with distinct ids), for scale and scrolling shots. */
export function libraryItems(count: number): PaperListItem[] {
  return Array.from({ length: count }, (_, index) => {
    const row = LIBRARY_ROWS[index % LIBRARY_ROWS.length]!;
    return listItem(row, index, uuid(0xb1, index + 1));
  });
}

function matches(item: PaperListItem, query: URLSearchParams): boolean {
  const text = query.get("q")?.toLowerCase();
  if (text && !(item.title ?? "").toLowerCase().includes(text)) return false;
  const seed = query.get("is_seed");
  if (seed !== null && String(item.is_seed) !== seed) return false;
  const statuses = query.getAll("status");
  if (statuses.length > 0 && !statuses.includes(item.status)) return false;
  const pdf = query.getAll("pdf_status");
  if (pdf.length > 0 && !pdf.includes(item.pdf_status)) return false;
  const types = query.getAll("type");
  if (types.length > 0 && !types.includes(item.primary_type?.key ?? "")) return false;
  const label = query.get("label_id");
  if (label !== null && !(item.labels ?? []).some((chip) => chip.label_id === label)) return false;
  const from = Number(query.get("year_from") ?? Number.NaN);
  if (!Number.isNaN(from) && (item.year ?? 0) < from) return false;
  const to = Number(query.get("year_to") ?? Number.NaN);
  if (!Number.isNaN(to) && (item.year ?? 9999) > to) return false;
  return true;
}

/** No year last, whichever the direction. */
function compareYears(a: number | null | undefined, b: number | null | undefined, direction: 1 | -1): number {
  if (a == null || b == null) return a == null ? (b == null ? 0 : 1) : -1;
  return (a - b) * direction;
}

/** The API's orders (`paperz.library.sort`); ties end on the id, as there. */
function compareItems(sort: string | null): (a: PaperListItem, b: PaperListItem) => number {
  const byKeys = (a: PaperListItem, b: PaperListItem): number => {
    switch (sort) {
      case "year_desc":
      case "year_asc":
        return compareYears(a.year, b.year, sort === "year_desc" ? -1 : 1) || compareSortText(a.title, b.title);
      case "title":
        return compareSortText(a.title, b.title);
      case "author":
        return compareByAuthor(
          { family: familyName(a.authors[0]?.name), title: a.title },
          { family: familyName(b.authors[0]?.name), title: b.title },
        );
      default:
        return b.created_at.localeCompare(a.created_at);
    }
  };
  return (a, b) => byKeys(a, b) || a.id.localeCompare(b.id);
}

/** `GET /papers` over `items` with the page's filters, its sort and cursor paging. */
export function listRoute(items: readonly PaperListItem[]): FixtureRoute {
  return get("/api/v1/papers", ({ query }) => {
    const filtered = items.filter((item) => matches(item, query)).sort(compareItems(query.get("sort")));
    const offset = Number(query.get("cursor") ?? 0);
    const limit = Number(query.get("limit") ?? 50);
    const page = filtered.slice(offset, offset + limit);
    const next = offset + limit < filtered.length ? String(offset + limit) : null;
    return { items: page, next_cursor: next };
  });
}

/** Slide 02's two live rows (illustrative): added today, one analyzing, one searching its PDF. */
export const SWE_AGENT_ID = uuid(0xb2, 1);
export const OPENHANDS_ID = uuid(0xb2, 2);

export const LIVE_ITEMS: PaperListItem[] = [
  {
    id: SWE_AGENT_ID,
    title: "SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering",
    year: 2024,
    venue: "Neural Information Processing Systems",
    authors: Array.from({ length: 7 }, (_, position) => ({
      id: uuid(0xb3, position + 1),
      name: ["John Yang", "Carlos E. Jimenez", "Alexander Wettig"][position] ?? `Author ${position + 1}`,
    })),
    citation_key: "yang2024",
    created_at: `${NOW.slice(0, 10)}T10:12:00Z`,
    is_seed: true,
    min_depth: 0,
    status: "analyzing",
    pdf_status: "found",
    primary_type: { key: "method", name: typeName("method") },
    citing_count: 1,
    labels: [],
  },
  {
    id: OPENHANDS_ID,
    title: "OpenHands: An Open Platform for AI Software Developers as Generalist Agents",
    year: 2024,
    venue: "arXiv.org",
    authors: Array.from({ length: 24 }, (_, position) => ({
      id: uuid(0xb4, position + 1),
      name: ["Xingyao Wang", "Boxuan Li", "Yufan Song"][position] ?? `Author ${position + 1}`,
    })),
    citation_key: "wang2024",
    created_at: `${NOW.slice(0, 10)}T10:05:00Z`,
    is_seed: true,
    min_depth: 0,
    status: "pdf_search",
    pdf_status: "searching",
    primary_type: null,
    citing_count: 1,
    labels: [],
  },
];

/** The stream event that names SWE-agent's running analysis sub-step ("Analyzing · summary"). */
export const LIVE_EVENTS: ScriptedEvent[] = [
  {
    afterMs: 50,
    type: "analysis.substep",
    data: { type: "analysis.substep", item_id: uuid(0xb5, 1), paper_id: SWE_AGENT_ID, substep: "summarize" },
  },
];

function labelCounts(items: readonly PaperListItem[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const item of items) {
    for (const chip of item.labels ?? []) counts[chip.label_id] = (counts[chip.label_id] ?? 0) + 1;
  }
  return counts;
}

/** The sample's labels with their seed counts (F1: 0 for a label only explored papers carry). */
function labelSeedCounts(items: readonly PaperListItem[]): Record<string, number> {
  const all = labelCounts(items);
  const seeds = labelCounts(items.filter((item) => item.is_seed));
  return Object.fromEntries(Object.keys(all).map((labelId) => [labelId, seeds[labelId] ?? 0]));
}

/** A label of the sample that no seed carries (the seeds view of it is empty). */
export const NO_SEED_LABEL_ID: string = (() => {
  const seeds = labelSeedCounts(LIBRARY_ITEMS);
  const all = labelCounts(LIBRARY_ITEMS);
  const candidates = Object.keys(seeds).filter((labelId) => seeds[labelId] === 0);
  candidates.sort((a, b) => (all[b] ?? 0) - (all[a] ?? 0));
  const busiest = candidates[0];
  if (busiest === undefined) throw new Error("every sample label is on a seed");
  return busiest;
})();

/** `GET /papers/counts`: the live library's preset counts (slide 02), the sample's label counts
 * (all papers, and the seeds among them). */
export const countsRoute: FixtureRoute = get("/api/v1/papers/counts", () => ({
  all: 452,
  seeds: 41,
  explored: 411,
  needs_pdf: 37,
  labels: labelCounts(LIBRARY_ITEMS),
  label_seeds: labelSeedCounts(LIBRARY_ITEMS),
}));

/** The library of slide 02: today's two live rows, then the sample. */
export const libraryWithLive: FixtureRoute[] = [listRoute([...LIVE_ITEMS, ...LIBRARY_ITEMS])];

/** A library with no paper yet (first run). */
export const emptyLibrary: FixtureRoute[] = [
  listRoute([]),
  get("/api/v1/papers/counts", () => ({ all: 0, seeds: 0, explored: 0, needs_pdf: 0, labels: {}, label_seeds: {} })),
];

export const routes: FixtureRoute[] = [listRoute(LIBRARY_ITEMS), countsRoute];

/** The live library's size (slide 02), for the scroll measurement. */
export const largeLibrary: FixtureRoute[] = [listRoute(libraryItems(452))];

/** Sprint 5 (U8, objective 7): wheels through the whole reading list (the next pages load on the
 * way) and prints the frame times and long tasks seen meanwhile (`library-perf`, opt-in). */
export const measureLibraryScroll: Action = async (page) => {
  await page.evaluate(() => {
    const perf = { longTasks: [] as number[], frames: [] as number[], running: true };
    (window as unknown as { __libraryPerf: typeof perf }).__libraryPerf = perf;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) perf.longTasks.push(entry.duration);
    }).observe({ type: "longtask" });
    let last = performance.now();
    const tick = (now: number): void => {
      perf.frames.push(now - last);
      last = now;
      if (perf.running) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  const box = await page.locator('css=[role="list"][aria-label="Papers"]').boundingBox();
  if (box === null) return;
  await page.mouse.move(box.x + box.width / 2, Math.min(box.y + 200, 600));
  const started = Date.now();
  let previous = -1;
  let still = 0;
  for (let step = 0; step < 1500 && still < 40; step += 1) {
    await page.mouse.wheel(0, 240);
    await page.waitForTimeout(16);
    const y = await page.evaluate(() => window.scrollY);
    still = y === previous ? still + 1 : 0;
    previous = y;
  }
  const elapsed = Date.now() - started;
  const result = await page.evaluate(() => {
    const perf = (window as unknown as { __libraryPerf: { longTasks: number[]; frames: number[]; running: boolean } }).__libraryPerf;
    perf.running = false;
    const frames = perf.frames.slice(1).sort((a, b) => a - b);
    const at = (q: number): number => Math.round((frames[Math.min(frames.length - 1, Math.floor(frames.length * q))] ?? 0) * 10) / 10;
    return {
      frames: frames.length,
      p50: at(0.5),
      p95: at(0.95),
      max: Math.round(frames.at(-1) ?? 0),
      over50ms: frames.filter((frame) => frame > 50).length,
      longTasks: perf.longTasks.length,
      longTaskMs: Math.round(perf.longTasks.reduce((sum, value) => sum + value, 0)),
      longestTaskMs: Math.round(Math.max(0, ...perf.longTasks)),
      rowsInDom: document.querySelectorAll('[role="listitem"][data-status]').length,
      lastRow: Math.max(0, ...Array.from(document.querySelectorAll("[role='listitem'][data-index]"), (row) => Number(row.getAttribute("data-index")))),
      scrollY: Math.round(window.scrollY),
    };
  });
  console.log(`library scroll (452 rows, ${elapsed} ms): ${JSON.stringify(result)}`);
};
