/**
 * Shared test doubles for the page tests: a mock of the `@/lib/api` client (`api`) plus
 * fixture factories and a small in-memory implementation of the papers/citations endpoints, so
 * the tests exercise the real query plumbing (filters, cursor pagination, directions) without
 * any network. Every test file wires the mock in with:
 *
 *   vi.mock("@/lib/api", async () => {
 *     const { mockApi } = await import("@/components/papers/test-mocks");
 *     return { api: mockApi };
 *   });
 */

import type { components } from "@/api/schema";
import type { User } from "@/api/auth-api";

type PaperListItem = components["schemas"]["PaperListItem"];
type PaperDetail = components["schemas"]["PaperDetail"];
type CitationEdge = components["schemas"]["CitationEdge"];
type AuthorOut = components["schemas"]["AuthorOut"];
type ArtifactOut = components["schemas"]["ArtifactOut"];
type QueueOverview = components["schemas"]["QueueOverview"];
type LabelPoolOut = components["schemas"]["LabelPoolOut"];
type LabelOut = components["schemas"]["LabelOut"];
type PaperLabelChip = components["schemas"]["PaperLabelChip"];

/** An empty queue overview: what `GET /api/v1/queue` returns when nothing is queued or running. */
export const EMPTY_QUEUE_OVERVIEW: QueueOverview = {
  paused: false,
  paused_reason: null,
  concurrency: 1,
  running: null,
  counts: { by_state: {} },
  next_items: [],
  eta_seconds: null,
  paused_sources: [],
};

/** The `api` object handed to `vi.mock("@/lib/api")`; tests set its method implementations. */
export const mockApi = {
  GET: vi.fn(),
  POST: vi.fn(),
  PATCH: vi.fn(),
  DELETE: vi.fn(),
};

export const TEST_USER: User = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "ada@example.org",
  name: "Ada",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

let idCounter = 0;
function nextId(prefix: string): string {
  idCounter += 1;
  return `${prefix}-${String(idCounter).padStart(4, "0")}`;
}

export function makeAuthor(name: string, overrides: Partial<AuthorOut> = {}): AuthorOut {
  return { id: nextId("author"), name, ...overrides };
}

export function makeListItem(overrides: Partial<PaperListItem> = {}): PaperListItem {
  return {
    id: nextId("paper"),
    title: "Example Paper",
    authors: [makeAuthor("Ada Lovelace")],
    year: 2024,
    venue: "ExampleConf",
    status: "ready",
    pdf_status: "found",
    in_library: false,
    citation_key: null,
    created_at: "2026-11-20T09:30:00Z",
    ...overrides,
  };
}

export function makePdfArtifact(overrides: Partial<ArtifactOut> = {}): ArtifactOut {
  return {
    id: nextId("artifact"),
    kind: "pdf",
    storage_key: "pdf/ab/cd/abcdef.pdf",
    sha256: "abcdef0123456789",
    mime: "application/pdf",
    source: "unpaywall",
    label: "Publisher PDF",
    ...overrides,
  };
}

export function makeDetail(
  overrides: Partial<PaperDetail> & Partial<PaperListItem> = {},
): PaperDetail {
  const listItem = makeListItem(overrides as Partial<PaperListItem>);
  return {
    ...listItem,
    abstract: "An abstract.",
    publication_date: "2024-05-01",
    ids: { doi: "10.1234/example", arxiv_id: "2401.00001", s2_id: "s2id-1" },
    field_sources: { title: "s2", abstract: "s2", venue: "crossref", year: "arxiv" },
    artifacts: [
      {
        id: nextId("artifact"),
        kind: "landing_url",
        url: "https://arxiv.org/abs/2401.00001",
        source: "arxiv",
      },
      makePdfArtifact(),
    ],
    queue: null,
    discovered_from: null,
    added_by: null,
    updated_at: "2026-11-25T17:45:00Z",
    ...overrides,
  } as PaperDetail;
}

export function makePool(overrides: Partial<LabelPoolOut> = {}): LabelPoolOut {
  return {
    id: nextId("pool"),
    name: "Topics",
    description: null,
    guidance: null,
    auto_label: true,
    max_labels_per_paper: 5,
    version: 1,
    archived_at: null,
    label_count: 0,
    created_at: "2026-11-20T09:30:00Z",
    updated_at: "2026-11-20T09:30:00Z",
    ...overrides,
  };
}

export function makeLabel(overrides: Partial<LabelOut> = {}): LabelOut {
  return {
    id: nextId("label"),
    pool_id: "pool-1",
    name: "Graph neural networks",
    description: null,
    created_by: "llm",
    created_from_paper_id: null,
    merged_into: null,
    aliases: [],
    paper_count: 0,
    created_at: "2026-11-20T09:30:00Z",
    updated_at: "2026-11-20T09:30:00Z",
    ...overrides,
  };
}

export function makeCitationEdge(
  citing: PaperListItem,
  overrides: Partial<CitationEdge> = {},
): CitationEdge {
  return {
    id: nextId("citation"),
    citing,
    cited: null,
    kind: "unresolved",
    raw_reference: "Doe J. Some raw reference. 2020.",
    sources: ["crossref"],
    contexts: [],
    ...overrides,
  };
}

export function ok(data: unknown) {
  return {
    data,
    error: undefined,
    response: new Response(JSON.stringify(data), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  };
}

export function fail(status: number, detail: unknown) {
  return {
    data: undefined,
    error: typeof detail === "string" ? { detail } : detail,
    response: new Response(JSON.stringify({ detail }), { status }),
  };
}

interface FakeBackendOptions {
  papers: PaperDetail[];
  /** (citing_id, cited_id | null, edge overrides) */
  citations?: Array<[string, string | null, Partial<CitationEdge>?]>;
  /** Served for `GET /api/v1/queue` (the paper page's Run next reads it); default: empty. */
  queueOverview?: QueueOverview;
  /** Served for `GET /api/v1/label-pools` (default: no pools). */
  pools?: LabelPoolOut[];
  /** Served for `GET /api/v1/label-pools/{pool_id}/labels` (filtered by pool). */
  poolLabels?: LabelOut[];
  /** When given, `GET /api/v1/papers/{paper_id}/notes` serves these notes (by paper id;
   * no entry = no note) and `GET /api/v1/papers/{paper_id}/annotations` an empty list. */
  notes?: Record<string, string>;
}

interface CallOptions {
  params?: {
    path?: { paper_id?: string; pool_id?: string; label_id?: string };
    query?: Record<string, unknown>;
  };
}

/**
 * Install an in-memory implementation of the papers + citations GET endpoints on `mockApi.GET`,
 * with simplified API semantics (filters, offset-as-cursor pagination, citation directions).
 */
export function installFakeBackend({
  papers,
  citations = [],
  queueOverview,
  pools = [],
  poolLabels = [],
  notes,
}: FakeBackendOptions): void {
  const listItems = new Map(papers.map((paper) => [paper.id, paper]));
  // PaperDetail has optional fields where PaperListItem has required ones, hence the cast.
  const byId = (id: string | null | undefined): PaperListItem | null =>
    id == null ? null : ((listItems.get(id) ?? null) as PaperListItem | null);

  // The detail's `labels` are grouped by pool; the list rows carry flat chips,
  // without the human-removed ones.
  const toChips = (paper: PaperDetail): PaperLabelChip[] =>
    (paper.labels ?? []).flatMap((group) =>
      (group.labels ?? [])
        .filter((label) => !label.rejected)
        .map((label) => ({ label_id: label.label_id, name: label.name, pool_id: group.pool_id })),
    );

  mockApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    if (path === "/api/v1/queue") {
      return Promise.resolve(ok(queueOverview ?? EMPTY_QUEUE_OVERVIEW));
    }
    if (path === "/api/v1/papers") {
      const query = options?.params?.query ?? {};
      let items = [...papers];
      // The API lists library papers only; an explicit `in_library` query (tests) overrides that.
      const inLibraryFilter = typeof query.in_library === "boolean" ? query.in_library : true;
      items = items.filter((paper) => paper.in_library === inLibraryFilter);
      if (typeof query.status === "string")
        items = items.filter((paper) => paper.status === query.status);
      if (typeof query.pdf_status === "string")
        items = items.filter((paper) => paper.pdf_status === query.pdf_status);
      if (typeof query.in_library === "boolean")
        items = items.filter((paper) => paper.in_library === query.in_library);
      const yearFrom = query.year_from;
      const yearTo = query.year_to;
      if (typeof yearFrom === "number")
        items = items.filter((paper) => paper.year != null && paper.year >= yearFrom);
      if (typeof yearTo === "number")
        items = items.filter((paper) => paper.year != null && paper.year <= yearTo);
      if (typeof query.q === "string" && query.q !== "") {
        const needle = query.q.toLowerCase();
        items = items.filter(
          (paper) => paper.title != null && paper.title.toLowerCase().includes(needle),
        );
      }
      // Server-side filters: label, pool and effective primary type.
      if (typeof query.label_id === "string")
        items = items.filter((paper) =>
          toChips(paper).some((chip) => chip.label_id === query.label_id),
        );
      if (typeof query.pool_id === "string")
        items = items.filter((paper) => toChips(paper).some((chip) => chip.pool_id === query.pool_id));
      if (typeof query.type === "string") {
        const asListItem = (paper: PaperDetail) => paper as unknown as PaperListItem;
        items = items.filter((paper) => asListItem(paper).primary_type?.key === query.type);
      }
      const limit = typeof query.limit === "number" ? query.limit : 50;
      const offset = typeof query.cursor === "string" ? Number.parseInt(query.cursor, 10) : 0;
      const page = items.slice(offset, offset + limit);
      const nextCursor = offset + limit < items.length ? String(offset + limit) : null;
      return Promise.resolve(
        ok({
          items: page.map((paper) => ({
            ...(paper as unknown as PaperListItem),
            authors: paper.authors,
            labels: toChips(paper),
          })),
          next_cursor: nextCursor,
        }),
      );
    }
    if (path === "/api/v1/label-pools") {
      return Promise.resolve(ok({ items: pools }));
    }
    if (path === "/api/v1/label-pools/{pool_id}/labels") {
      const poolId = options?.params?.path?.pool_id;
      return Promise.resolve(
        ok({ items: poolLabels.filter((label) => label.pool_id === poolId), next_cursor: null }),
      );
    }
    if (path === "/api/v1/papers/{paper_id}") {
      const paper = papers.find((item) => item.id === options?.params?.path?.paper_id);
      return Promise.resolve(paper ? ok(paper) : fail(404, "paper not found"));
    }
    if (notes !== undefined && path === "/api/v1/papers/{paper_id}/notes") {
      const note = notes[options?.params?.path?.paper_id ?? ""];
      return Promise.resolve(
        ok({ note_md: note ?? null, updated_at: note === undefined ? null : "2026-11-26T10:00:00Z" }),
      );
    }
    if (notes !== undefined && path === "/api/v1/papers/{paper_id}/annotations") {
      return Promise.resolve(ok({ current_artifact_id: null, current: [], other_pdfs: [] }));
    }
    if (path === "/api/v1/papers/{paper_id}/citations") {
      const paperId = options?.params?.path?.paper_id;
      if (!papers.some((item) => item.id === paperId))
        return Promise.resolve(fail(404, "paper not found"));
      const direction = options?.params?.query?.direction === "in" ? "in" : "out";
      const items = citations
        .filter(([citingId, citedId]) =>
          direction === "out" ? citingId === paperId : citedId === paperId,
        )
        .map(([citingId, citedId, overrides], index) => ({
          ...makeCitationEdge(byId(citingId) ?? makeListItem(), {
            cited: byId(citedId),
            id: `citation-${index}`,
            ...overrides,
          }),
        }));
      return Promise.resolve(ok({ items, next_cursor: null }));
    }
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
}

/** jsdom lacks a few APIs radix-ui needs; stub them once per test file. */
export function installDomStubs(): void {
  window.HTMLElement.prototype.scrollIntoView = () => {};
  window.HTMLElement.prototype.hasPointerCapture = () => false;
  window.HTMLElement.prototype.releasePointerCapture = () => {};
  window.HTMLElement.prototype.setPointerCapture = () => {};
  if (typeof window.ResizeObserver === "undefined") {
    window.ResizeObserver = class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    } as unknown as typeof ResizeObserver;
  }
}
