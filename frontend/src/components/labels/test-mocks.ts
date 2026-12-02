/**
 * Shared test doubles for the T35 labels/reviews UI tests: a mock of the `@/lib/api` client
 * (`api`) plus fixture factories and a small stateful in-memory implementation of the T30
 * labels/pools/reviews endpoints (pools CRUD, labels list/detail/create/rename/merge, the
 * recent feed, the review page + revisions + rebuild, the backfill and the status,
 * and `GET /papers/{id}` for the recent feed's creating paper). Every test file wires the mock:
 *
 *   vi.mock("@/lib/api", async () => {
 *     const { mockApi } = await import("@/components/labels/test-mocks");
 *     return { api: mockApi };
 *   });
 *
 * and mocks `@/api/auth-api`'s `fetchMe` / `fetchSetupRequired` for the session.
 */

import type { components } from "@/api/schema";
import type { User } from "@/api/auth-api";

type LabelPoolOut = components["schemas"]["LabelPoolOut"];
type LabelOut = components["schemas"]["LabelOut"];
type LabelDetail = components["schemas"]["LabelDetail"];
type LabeledPaperOut = components["schemas"]["LabeledPaperOut"];
type PaperListItem = components["schemas"]["PaperListItem"];
type PaperDetail = components["schemas"]["PaperDetail"];
type ReviewPageOut = components["schemas"]["ReviewPageOut"];
type ReviewPageSaveResponse = components["schemas"]["ReviewPageSaveResponse"];
type ReviewRevisionOut = components["schemas"]["ReviewRevisionOut"];
type ReviewRevisionSummary = components["schemas"]["ReviewRevisionSummary"];
type ReviewStatusOut = components["schemas"]["ReviewStatusOut"];
type ReviewBuildMode = components["schemas"]["ReviewBuildMode"];

/** The `api` object handed to `vi.mock("@/lib/api")`; tests set its method implementations. */
export const mockApi = {
  GET: vi.fn(),
  POST: vi.fn(),
  PUT: vi.fn(),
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

export const MEMBER_USER: User = {
  id: "22222222-2222-4222-8222-222222222222",
  email: "bob@example.org",
  name: "Bob",
  role: "member",
  created_at: "2026-11-26T11:00:00Z",
};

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

let idCounter = 0;
export function nextId(prefix: string): string {
  idCounter += 1;
  return `${prefix}-${String(idCounter).padStart(4, "0")}`;
}

// --------------------------------------------------------------------------- fixtures

export function makePool(overrides: Partial<LabelPoolOut> = {}): LabelPoolOut {
  return {
    id: nextId("pool"),
    name: "Topics",
    description: "Research topics.",
    guidance: "Short, reusable names.",
    auto_label: true,
    max_labels_per_paper: 5,
    version: 1,
    label_count: 0,
    archived_at: null,
    created_at: "2026-11-30T09:00:00Z",
    updated_at: "2026-11-30T09:00:00Z",
    ...overrides,
  };
}

export function makeLabel(overrides: Partial<LabelOut> = {}): LabelOut {
  return {
    id: nextId("label"),
    pool_id: overrides.pool_id ?? "pool-0001",
    name: "Transformers",
    description: "Attention-based models.",
    aliases: [],
    paper_count: 0,
    created_by: "llm",
    created_from_paper_id: null,
    merged_into: null,
    created_at: "2026-12-01T08:00:00Z",
    updated_at: "2026-12-01T08:00:00Z",
    ...overrides,
  };
}

export function makePaper(overrides: Partial<PaperListItem> = {}): PaperListItem {
  return {
    id: nextId("paper"),
    title: "Attention Is All You Need",
    authors: [{ id: nextId("author"), name: "Ashish Vaswani" }],
    year: 2017,
    venue: "NeurIPS",
    status: "ready",
    pdf_status: "found",
    is_seed: true,
    min_depth: 0,
    citation_key: "vaswani2017attention",
    created_at: "2026-11-20T09:30:00Z",
    ...overrides,
  };
}

export function makeDetail(overrides: Partial<PaperDetail> & Partial<PaperListItem> = {}): PaperDetail {
  const listItem = makePaper(overrides as Partial<PaperListItem>);
  return {
    ...listItem,
    abstract: "An abstract.",
    publication_date: "2017-06-12",
    ids: { doi: "10.48550/arXiv.1706.03762" },
    field_sources: { title: "s2", abstract: "s2", venue: "arxiv", year: "arxiv" },
    artifacts: [],
    queue: null,
    discovered_from: null,
    added_by: null,
    updated_at: "2026-11-25T17:45:00Z",
    ...overrides,
  } as PaperDetail;
}

export function makeLabeledPaper(
  paper: PaperListItem,
  overrides: Partial<LabeledPaperOut> = {},
): LabeledPaperOut {
  return {
    paper,
    source: "llm",
    confidence: 0.9,
    rationale: "Clearly about attention.",
    basis: "full_text",
    rejected: false,
    ...overrides,
  };
}

export function makeReviewPage(labelId: string, overrides: Partial<ReviewPageOut> = {}): ReviewPageOut {
  return {
    label_id: labelId,
    has_page: true,
    content_md: "# Review\n\nSee [@vaswani2017attention].",
    updated_at: "2026-12-01T10:00:00Z",
    updated_by: "llm",
    updated_by_model: "mistral-large-4",
    updated_by_user_id: null,
    last_built_at: "2026-12-01T10:00:00Z",
    built_through: "2026-12-01T09:00:00Z",
    last_full_build_at: "2026-12-01T10:00:00Z",
    papers_at_full_build: 3,
    needs_full_rebuild: false,
    pending_papers: 0,
    ...overrides,
  };
}

export function makeRevision(
  labelId: string,
  overrides: Partial<ReviewRevisionOut> = {},
): ReviewRevisionOut {
  return {
    id: nextId("rev"),
    label_id: labelId,
    content_md: "# Review\n\nOld content.",
    author: "llm",
    user_id: null,
    model: "mistral-large-4",
    trigger: "nightly",
    created_at: "2026-12-01T09:00:00Z",
    ...overrides,
  };
}

export function makeReviewStatus(overrides: Partial<ReviewStatusOut> = {}): ReviewStatusOut {
  return {
    labels_pending: 2,
    last_run_cost_usd: 0.31,
    last_run: {
      id: "run-0001",
      trigger: "manual",
      started_at: "2026-12-01T03:00:00+01:00",
      finished_at: "2026-12-01T03:04:00+01:00",
      labels_built: 4,
      labels_failed: 0,
      cost_usd: 0.31,
      error: null,
    },
    ...overrides,
  };
}

// --------------------------------------------------------------------------- fake backend

export interface LabelsDb {
  pools: LabelPoolOut[];
  labels: LabelOut[];
  papers: PaperDetail[];
  /** label id -> its labelled papers (what `GET /labels/{id}` returns). */
  paperLabels: Record<string, LabeledPaperOut[]>;
  reviewPages: Record<string, ReviewPageOut>;
  /** label id -> revisions, oldest first (the API lists them newest first). */
  revisions: Record<string, ReviewRevisionOut[]>;
  status: ReviewStatusOut;
  /** What `POST /label-pools/{id}/label-papers` estimates/enqueues. */
  backfill: { papers: number; calls: number; cost: number | null };
  /** What `POST /labels/{id}/review/rebuild?estimate_only=true` returns. */
  rebuildEstimate: { papers: number; calls: number; cost: number | null };
}

interface CallOptions {
  params?: { path?: Record<string, string>; query?: Record<string, unknown> };
  body?: Record<string, unknown>;
}

const SAVE_BASE = Date.parse("2026-12-01T10:00:00Z");
let saveCounter = 0;
function nextSaveTime(): string {
  saveCounter += 1;
  return new Date(SAVE_BASE + saveCounter * 60_000).toISOString();
}

function pageOrDefault(db: LabelsDb, labelId: string): ReviewPageOut {
  const existing = db.reviewPages[labelId];
  if (existing != null) return existing;
  const label = db.labels.find((l) => l.id === labelId);
  return {
    label_id: labelId,
    has_page: false,
    content_md: "",
    updated_at: label?.updated_at ?? "2026-12-01T08:00:00Z",
    updated_by: "llm",
    updated_by_model: null,
    updated_by_user_id: null,
    last_built_at: null,
    built_through: null,
    last_full_build_at: null,
    papers_at_full_build: null,
    needs_full_rebuild: false,
    pending_papers: (db.paperLabels[labelId] ?? []).length,
  };
}

function savePage(
  db: LabelsDb,
  labelId: string,
  content: string,
  trigger: ReviewRevisionOut["trigger"],
): ReviewPageSaveResponse {
  const page = pageOrDefault(db, labelId);
  const now = nextSaveTime();
  const revision: ReviewRevisionOut = {
    id: nextId("rev"),
    label_id: labelId,
    content_md: content,
    author: trigger === "edit" || trigger === "restore" ? "user" : "llm",
    user_id: trigger === "edit" || trigger === "restore" ? TEST_USER.id : null,
    model: trigger === "edit" || trigger === "restore" ? null : "mistral-large-4",
    trigger,
    created_at: now,
  };
  db.revisions[labelId] = [...(db.revisions[labelId] ?? []), revision];
  const newPage: ReviewPageOut = {
    ...page,
    has_page: true, // a save means the label now has a page
    content_md: content,
    updated_at: now,
    updated_by: revision.author,
    updated_by_model: revision.model,
    updated_by_user_id: revision.user_id,
  };
  db.reviewPages[labelId] = newPage;
  return { page: newPage, revision, overwrote_newer: false };
}

function paginate<T>(items: T[], query: Record<string, unknown> | undefined) {
  const limit = typeof query?.limit === "number" ? query.limit : 50;
  const offset = typeof query?.cursor === "string" && query.cursor !== "" ? Number.parseInt(query.cursor, 10) : 0;
  const page = items.slice(offset, offset + limit);
  const nextCursor = offset + limit < items.length ? String(offset + limit) : null;
  return { items: page, next_cursor: nextCursor };
}

/**
 * Install the stateful fake of the labels/pools/reviews endpoints on `mockApi`. Unknown paths
 * answer 404 so tests notice missing fakes.
 */
export function installLabelsApi(db: LabelsDb): void {
  mockApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    const p = options?.params?.path ?? {};
    const q = options?.params?.query ?? {};
    if (path === "/api/v1/label-pools") {
      let pools = [...db.pools].sort((a, b) => a.name.localeCompare(b.name));
      pools = pools.sort((a, b) => Number(b.archived_at == null) - Number(a.archived_at == null));
      if (!q.include_archived) pools = pools.filter((pool) => pool.archived_at == null);
      return Promise.resolve(ok({ items: pools.map((pool) => ({ ...pool })) }));
    }
    if (path === "/api/v1/label-pools/{pool_id}/labels") {
      let labels = db.labels.filter((label) => label.pool_id === p.pool_id);
      if (!q.include_merged) labels = labels.filter((label) => label.merged_into == null);
      labels = [...labels].sort((a, b) => a.name.localeCompare(b.name));
      return Promise.resolve(ok(paginate(labels.map((l) => ({ ...l })), q)));
    }
    if (path === "/api/v1/labels/recent") {
      const recent = [...db.labels].sort((a, b) => b.created_at.localeCompare(a.created_at));
      return Promise.resolve(ok(paginate(recent.map((l) => ({ ...l })), q)));
    }
    if (path === "/api/v1/labels/{label_id}") {
      const label = db.labels.find((l) => l.id === p.label_id);
      if (label == null) return Promise.resolve(fail(404, "label not found"));
      const detail: LabelDetail = {
        label: { ...label },
        papers: db.paperLabels[label.id] ?? [],
        next_cursor: null,
      };
      return Promise.resolve(ok(detail));
    }
    if (path === "/api/v1/labels/{label_id}/review") {
      if (!db.labels.some((l) => l.id === p.label_id)) return Promise.resolve(fail(404, "label not found"));
      return Promise.resolve(ok({ ...pageOrDefault(db, p.label_id ?? "") }));
    }
    if (path === "/api/v1/labels/{label_id}/review/revisions") {
      const revisions = [...(db.revisions[p.label_id ?? ""] ?? [])].sort((a, b) =>
        b.created_at.localeCompare(a.created_at),
      );
      const summaries: ReviewRevisionSummary[] = revisions.map((r) => ({
        id: r.id,
        label_id: r.label_id,
        author: r.author,
        user_id: r.user_id,
        model: r.model,
        trigger: r.trigger,
        created_at: r.created_at,
      }));
      return Promise.resolve(ok(paginate(summaries, q)));
    }
    if (path === "/api/v1/labels/{label_id}/review/revisions/{revision_id}") {
      const revision = (db.revisions[p.label_id ?? ""] ?? []).find((r) => r.id === p.revision_id);
      return Promise.resolve(revision ? ok({ ...revision }) : fail(404, "revision not found"));
    }
    if (path === "/api/v1/reviews/status") {
      return Promise.resolve(ok({ ...db.status }));
    }
    if (path === "/api/v1/papers/{paper_id}") {
      const paper = db.papers.find((item) => item.id === p.paper_id);
      return Promise.resolve(paper ? ok(paper) : fail(404, "paper not found"));
    }
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });

  mockApi.POST.mockImplementation((path: string, options?: CallOptions) => {
    const p = options?.params?.path ?? {};
    const body = options?.body ?? {};
    if (path === "/api/v1/label-pools") {
      const name = String(body.name ?? "");
      if (db.pools.some((pool) => pool.archived_at == null && pool.name.toLowerCase() === name.toLowerCase())) {
        return Promise.resolve(fail(409, "a pool with that name already exists"));
      }
      const pool = makePool({
        id: nextId("pool"),
        name,
        description: (body.description as string | null) ?? null,
        guidance: (body.guidance as string | null) ?? null,
        auto_label: (body.auto_label as boolean | undefined) ?? true,
        max_labels_per_paper: Number(body.max_labels_per_paper ?? 5),
        version: 1,
        created_at: "2026-12-02T09:00:00Z",
        updated_at: "2026-12-02T09:00:00Z",
      });
      db.pools.push(pool);
      return Promise.resolve(ok({ ...pool }));
    }
    if (path === "/api/v1/label-pools/{pool_id}/archive") {
      const pool = db.pools.find((item) => item.id === p.pool_id);
      if (pool == null) return Promise.resolve(fail(404, "pool not found"));
      pool.archived_at = "2026-12-02T09:00:00Z";
      return Promise.resolve(ok({ ...pool }));
    }
    if (path === "/api/v1/label-pools/{pool_id}/label-papers") {
      const pool = db.pools.find((item) => item.id === p.pool_id);
      if (pool == null) return Promise.resolve(fail(404, "pool not found"));
      if (pool.auto_label === false) {
        return Promise.resolve(
          fail(409, `pool ${JSON.stringify(pool.name)} is manual (not labelled by the LLM); its labels are only put on papers by hand`),
        );
      }
      const estimateOnly = body.estimate_only === true;
      return Promise.resolve(
        ok({
          estimate_only: estimateOnly,
          papers: db.backfill.papers,
          estimated_calls: db.backfill.calls,
          estimated_cost_usd: db.backfill.cost,
          basis: `${db.backfill.papers} papers x 0.005 USD per paper per pool`,
          enqueued: estimateOnly ? null : db.backfill.papers,
        }),
      );
    }
    if (path === "/api/v1/labels") {
      const poolId = String(body.pool_id ?? "");
      const name = String(body.name ?? "").trim();
      const pool = db.pools.find((item) => item.id === poolId);
      if (pool == null) return Promise.resolve(fail(404, "pool not found"));
      const collision = db.labels.some(
        (label) =>
          label.pool_id === poolId &&
          label.merged_into == null &&
          (label.name.toLowerCase() === name.toLowerCase() ||
            (label.aliases ?? []).some((alias) => alias.toLowerCase() === name.toLowerCase())),
      );
      if (collision) return Promise.resolve(fail(409, "the pool already has a label or alias with that name"));
      const label = makeLabel({
        id: nextId("label"),
        pool_id: poolId,
        name,
        description: (body.description as string | null) ?? null,
        created_by: "user",
        created_at: "2026-12-02T09:00:00Z",
        updated_at: "2026-12-02T09:00:00Z",
      });
      db.labels.push(label);
      pool.label_count += 1;
      return Promise.resolve(ok({ ...label }));
    }
    if (path === "/api/v1/labels/{label_id}/merge") {
      const source = db.labels.find((l) => l.id === p.label_id);
      const target = db.labels.find((l) => l.id === String(body.into ?? ""));
      if (source == null || target == null) return Promise.resolve(fail(404, "label not found"));
      if (target.merged_into != null) return Promise.resolve(fail(404, "target is merged itself"));
      if (source.id === target.id) return Promise.resolve(fail(422, "cannot merge a label into itself"));
      source.merged_into = target.id;
      target.aliases = [...new Set([...(target.aliases ?? []), source.name, ...(source.aliases ?? [])])];
      const moved = [...(db.paperLabels[target.id] ?? []), ...(db.paperLabels[source.id] ?? [])];
      db.paperLabels[target.id] = moved;
      target.paper_count = moved.length;
      source.paper_count = 0;
      return Promise.resolve(ok({ ...target }));
    }
    if (path === "/api/v1/labels/{label_id}/review/rebuild") {
      const labelId = p.label_id ?? "";
      if (!db.labels.some((l) => l.id === labelId)) return Promise.resolve(fail(404, "label not found"));
      const mode = (body.mode as ReviewBuildMode | undefined) ?? "incremental";
      const estimateOnly = body.estimate_only === true;
      return Promise.resolve(
        ok({
          estimate_only: estimateOnly,
          mode,
          papers: estimateOnly ? db.rebuildEstimate.papers : null,
          estimated_calls: estimateOnly ? db.rebuildEstimate.calls : null,
          estimated_cost_usd: estimateOnly ? db.rebuildEstimate.cost : null,
          basis: estimateOnly ? `${db.rebuildEstimate.papers} papers, ${db.rebuildEstimate.calls} calls` : null,
          run_id: estimateOnly ? null : nextId("run"),
        }),
      );
    }
    if (path === "/api/v1/labels/{label_id}/review/revisions/{revision_id}/restore") {
      const labelId = p.label_id ?? "";
      const revisionId = p.revision_id ?? "";
      const revision = (db.revisions[labelId] ?? []).find((r) => r.id === revisionId);
      if (revision == null) return Promise.resolve(fail(404, "revision not found"));
      return Promise.resolve(ok(savePage(db, labelId, revision.content_md, "restore")));
    }
    return Promise.resolve(fail(404, `no fake for POST ${path}`));
  });

  mockApi.PATCH.mockImplementation((path: string, options?: CallOptions) => {
    const p = options?.params?.path ?? {};
    const body = options?.body ?? {};
    if (path === "/api/v1/labels/{label_id}") {
      const label = db.labels.find((l) => l.id === p.label_id);
      if (label == null) return Promise.resolve(fail(404, "label not found"));
      const newName = typeof body.name === "string" ? body.name.trim() : null;
      if (newName != null && newName !== "" && newName !== label.name) {
        const collision = db.labels.some(
          (other) =>
            other.id !== label.id &&
            other.pool_id === label.pool_id &&
            other.merged_into == null &&
            (other.name.toLowerCase() === newName.toLowerCase() ||
              (other.aliases ?? []).some((alias) => alias.toLowerCase() === newName.toLowerCase())),
        );
        if (collision) return Promise.resolve(fail(409, "name collision in the pool"));
        label.aliases = [...new Set([...(label.aliases ?? []), label.name])];
        label.name = newName;
      }
      if (body.description !== undefined) label.description = body.description as string | null;
      label.updated_at = "2026-12-02T09:00:00Z";
      return Promise.resolve(ok({ ...label }));
    }
    if (path === "/api/v1/label-pools/{pool_id}") {
      const pool = db.pools.find((item) => item.id === p.pool_id);
      if (pool == null) return Promise.resolve(fail(404, "pool not found"));
      const newName = typeof body.name === "string" ? body.name.trim() : null;
      if (newName != null && newName !== "" && newName !== pool.name) {
        if (db.pools.some((other) => other.id !== pool.id && other.archived_at == null && other.name.toLowerCase() === newName.toLowerCase())) {
          return Promise.resolve(fail(409, "name collision"));
        }
        pool.name = newName;
      }
      const description = body.description !== undefined ? (body.description as string | null) : pool.description;
      const guidance = body.guidance !== undefined ? (body.guidance as string | null) : pool.guidance;
      if (description !== pool.description || guidance !== pool.guidance) pool.version += 1;
      pool.description = description;
      pool.guidance = guidance;
      if (typeof body.auto_label === "boolean") pool.auto_label = body.auto_label;
      if (typeof body.max_labels_per_paper === "number") pool.max_labels_per_paper = body.max_labels_per_paper;
      pool.updated_at = "2026-12-02T09:00:00Z";
      return Promise.resolve(ok({ ...pool }));
    }
    return Promise.resolve(fail(404, `no fake for PATCH ${path}`));
  });

  mockApi.PUT.mockImplementation((path: string, options?: CallOptions) => {
    const body = options?.body ?? {};
    if (path === "/api/v1/labels/{label_id}/review") {
      const labelId = options?.params?.path?.label_id ?? "";
      if (!db.labels.some((l) => l.id === labelId)) return Promise.resolve(fail(404, "label not found"));
      const page = pageOrDefault(db, labelId);
      // `overwrote_newer`: the editor's base is older than the stored page.
      const base = typeof body.base_updated_at === "string" ? body.base_updated_at : null;
      const response = savePage(db, labelId, String(body.content_md ?? ""), "edit");
      return Promise.resolve(
        ok({ ...response, overwrote_newer: base != null && base < page.updated_at }),
      );
    }
    return Promise.resolve(fail(404, `no fake for PUT ${path}`));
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
