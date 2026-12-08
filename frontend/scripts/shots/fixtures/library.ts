/**
 * The library list (`GET /papers`): the 30 real sample rows, newest first, with the list filters
 * of the library page applied (seed, status, PDF, type, label, year, text). `libraryItems(n)`
 * repeats them for scale tests (virtualization).
 */

import type { components } from "../../../src/api/schema.d.ts";
import { get, NOW, uuid, type FixtureRoute } from "../lib/fixture.ts";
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

/** `GET /papers` over `items` with the page's filters and cursor paging. */
export function listRoute(items: readonly PaperListItem[]): FixtureRoute {
  return get("/api/v1/papers", ({ query }) => {
    const filtered = items.filter((item) => matches(item, query));
    const offset = Number(query.get("cursor") ?? 0);
    const limit = Number(query.get("limit") ?? 50);
    const page = filtered.slice(offset, offset + limit);
    const next = offset + limit < filtered.length ? String(offset + limit) : null;
    return { items: page, next_cursor: next };
  });
}

export const routes: FixtureRoute[] = [listRoute(LIBRARY_ITEMS)];
