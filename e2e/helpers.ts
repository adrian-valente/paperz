/**
 * Helpers for the Playwright suites (sprint 1: T12b; sprint 2: T27): authenticated API access
 * through the page's own request context (session cookie included), the shared UI bootstrap
 * (admin setup, add-paper dialog), event-based waits, a PDF buffer that passes the backend's
 * upload validation, and the invariant watcher that polls `GET /api/v1/queue` for the whole run.
 */

import { expect, type Page } from "@playwright/test";

export interface QueueItemView {
  id: string;
  state: string;
  depth: number;
  priority: number;
  current_step: string | null;
  paper: { id: string; title: string | null };
}

export interface QueueOverview {
  paused: boolean;
  running: QueueItemView | null;
  counts: { by_state: Record<string, number>; by_depth: Record<string, number> };
  next_items: QueueItemView[];
}

export interface PaperLabelChipView {
  label_id: string;
  name: string;
  pool_id: string;
}

export interface PaperListItem {
  id: string;
  title: string | null;
  status: string;
  pdf_status: string;
  min_depth: number;
  is_seed: boolean;
  citation_key: string | null;
  /** Sprint 3 (T30): the row's compact label chips. */
  labels: PaperLabelChipView[];
}

/** `GET /api/v1/queue` through the page's authenticated request context. */
export async function getQueue(page: Page): Promise<QueueOverview> {
  const response = await page.request.get("/api/v1/queue");
  if (!response.ok()) throw new Error(`GET /api/v1/queue -> HTTP ${response.status()}`);
  return (await response.json()) as QueueOverview;
}

/** `GET /api/v1/papers?limit=200[&status=...]` through the page's request context. */
export async function listPapers(page: Page, extraQuery = ""): Promise<PaperListItem[]> {
  const response = await page.request.get(`/api/v1/papers?limit=200${extraQuery}`);
  if (!response.ok()) throw new Error(`GET /api/v1/papers -> HTTP ${response.status()}`);
  return ((await response.json()) as { items: PaperListItem[] }).items;
}

/** `GET /api/v1/papers/{id}` through the page's request context. */
export async function getPaper(page: Page, id: string): Promise<PaperListItem> {
  const response = await page.request.get(`/api/v1/papers/${id}`);
  if (!response.ok()) throw new Error(`GET /api/v1/papers/${id} -> HTTP ${response.status()}`);
  return (await response.json()) as PaperListItem;
}

// --- Shared UI/API bootstrap (sprint 1 spec + sprint 2 spec) -------------------------------

/** The admin account both specs bootstrap through `/setup` (first signup becomes admin). */
export const E2E_ADMIN = {
  name: "E2E Admin",
  email: "admin@e2e.test",
  password: "correct-horse-battery-staple",
};

/**
 * Bootstrap the admin session and land on `/library`. On a fresh stack (as `make e2e` starts
 * it) this is the `/setup` flow (first signup becomes admin); when another spec already created
 * the admin on the same stack (`/setup` then bounces to `/login`), sign in with the same
 * credentials instead.
 */
export async function setupAdmin(page: Page): Promise<void> {
  const setupRequired = await page.request
    .get("/api/v1/auth/setup-required")
    .then((r) => r.json() as Promise<{ setup_required: boolean }>)
    .catch(() => null);
  if (setupRequired !== null && !setupRequired.setup_required) {
    await page.goto("/login");
    await page.getByLabel("Email").fill(E2E_ADMIN.email);
    await page.getByLabel("Password", { exact: true }).fill(E2E_ADMIN.password);
    await page.getByRole("button", { name: "Log in" }).click();
  } else {
    await page.goto("/setup");
    await page.getByLabel("Name").fill(E2E_ADMIN.name);
    await page.getByLabel("Email").fill(E2E_ADMIN.email);
    await page.getByLabel("Password", { exact: true }).fill(E2E_ADMIN.password);
    await page.getByLabel("Repeat password").fill(E2E_ADMIN.password);
    await page.getByRole("button", { name: "Create admin account" }).click();
  }
  await expect(page).toHaveURL(/\/library$/);
  await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();
}

/**
 * Add a paper through the library's add-paper dialog and return its id (parsed from the
 * dialog's "Open …" link). Waits for the dialog's success state.
 */
export async function addPaperViaUi(page: Page, identifier: string): Promise<string> {
  await page.getByRole("button", { name: "Add paper" }).click();
  const addDialog = page.getByRole("dialog");
  await addDialog.getByLabel("Identifier or URL").fill(identifier);
  await addDialog.getByRole("button", { name: "Add paper" }).click();
  const resultLink = addDialog.getByRole("link", { name: /^Open / });
  await expect(resultLink).toBeVisible({ timeout: 30_000 });
  await expect(addDialog.getByText("Added to your library")).toBeVisible();
  const seedHref = await resultLink.getAttribute("href");
  expect(seedHref).toMatch(/^\/papers\//);
  await page.keyboard.press("Escape");
  return seedHref!.split("/").pop()!;
}

// --- Sprint-2 API views (paper analysis outputs, citations, graph, admin) ----------------------

export interface TypeRefView {
  key: string;
  name: string | null;
}

export interface ClassificationView {
  primary: TypeRefView;
  secondary: TypeRefView[];
  confidence: number;
  rationale: string | null;
  source: "llm" | "human";
  stale: boolean;
  llm_suggestion: { primary: TypeRefView; secondary: TypeRefView[] } | null;
}

export interface SummaryView {
  type_key: string;
  fields: { key: string; label: string; value: string | null }[];
  tldr: string | null;
  contributions: string[];
  stale: boolean;
  version: number;
}

export interface ArtifactView {
  id: string;
  kind: string;
  url: string | null;
  /** Set for files paperz stores (served by `/api/v1/files/{id}`). */
  storage_key: string | null;
  label: string | null;
  source: string;
}

export interface PaperLabelView {
  label_id: string;
  name: string;
  pool_id: string;
  pool_name: string | null;
  source: "llm" | "human";
  confidence: number | null;
  rationale: string | null;
  basis: "full_text" | "abstract" | null;
  rejected: boolean;
}

export interface PaperLabelPoolGroupView {
  pool_id: string;
  pool_name: string | null;
  labels: PaperLabelView[];
}

export interface PaperDetailView extends Omit<PaperListItem, "labels"> {
  classification: ClassificationView | null;
  summary: SummaryView | null;
  artifacts: ArtifactView[];
  artifacts_by_kind: Record<string, ArtifactView[]>;
  analysis_status: "not_started" | "running" | "done" | "stale" | "failed";
  queue: { item_id: string; state: string; current_step: string | null } | null;
  /** Sprint 3 (T30): the paper's labels grouped by pool. */
  labels: PaperLabelPoolGroupView[];
  /** Sprint 4 (T40/T45): the stored PDF the reader opens, when the paper has one. */
  reader: { artifact_id: string; mime: string; page_count: number | null } | null;
  /** Sprint 4 (T40/T45): the paper's annotation count (the paper page's "Annotations (N)"). */
  annotation_count: number | null;
}

/** `GET /api/v1/papers/{id}` (full detail, with the sprint-2 analysis outputs). */
export async function getPaperDetail(page: Page, id: string): Promise<PaperDetailView> {
  const response = await page.request.get(`/api/v1/papers/${id}`);
  if (!response.ok()) throw new Error(`GET /api/v1/papers/${id} -> HTTP ${response.status()}`);
  return (await response.json()) as PaperDetailView;
}

export interface CitationTypeAssignmentView {
  key: string;
  confidence: number;
  source: "llm" | "human";
  rationale: string | null;
}

export interface CitationEdgeView {
  id: string;
  kind: "library" | "stub" | "unresolved";
  cited: { id: string; title: string | null } | null;
  contexts: string[];
  context_details: { sentence: string; section_kind: string | null; page: number | null }[];
  types: CitationTypeAssignmentView[];
  human_override: boolean;
  llm_suggestion: CitationTypeAssignmentView[];
}

/** `GET /api/v1/papers/{id}/citations?direction=out|in`. */
export async function getCitations(
  page: Page,
  id: string,
  direction: "out" | "in",
): Promise<CitationEdgeView[]> {
  const response = await page.request.get(
    `/api/v1/papers/${id}/citations?direction=${direction}&limit=200`,
  );
  if (!response.ok()) {
    throw new Error(`GET /api/v1/papers/${id}/citations -> HTTP ${response.status()}`);
  }
  return ((await response.json()) as { items: CitationEdgeView[] }).items;
}

export interface GraphNodeView {
  id: string;
  title: string | null;
  primary_type: TypeRefView | null;
  status: string;
  in_library_citations: number;
  /** Sprint 3 (T36): the node's effective label ids (for the highlight control). */
  label_ids: string[];
}

export interface GraphEdgeView {
  source: string;
  target: string;
  types: string[];
}

export interface LocalGraphView {
  nodes: GraphNodeView[];
  edges: GraphEdgeView[];
  truncated: boolean;
}

/** `GET /api/v1/graph/local?...` (e.g. `scope=ego&center=<id>&hops=1` or `scope=library`). */
export async function getLocalGraph(page: Page, query: string): Promise<LocalGraphView> {
  const response = await page.request.get(`/api/v1/graph/local?${query}`);
  if (!response.ok()) throw new Error(`GET /api/v1/graph/local?${query} -> HTTP ${response.status()}`);
  return (await response.json()) as LocalGraphView;
}

export interface UsageView {
  group_by: string;
  buckets: { key: string; calls: number; input_tokens: number; output_tokens: number; cost_usd: number | null }[];
  totals: { calls: number; input_tokens: number; output_tokens: number; cost_usd: number | null };
}

/** `GET /api/v1/admin/usage?group_by=task|model|day`. */
export async function getUsage(page: Page, groupBy: "task" | "model" | "day"): Promise<UsageView> {
  const response = await page.request.get(`/api/v1/admin/usage?group_by=${groupBy}`);
  if (!response.ok()) throw new Error(`GET /api/v1/admin/usage -> HTTP ${response.status()}`);
  return (await response.json()) as UsageView;
}

/** `GET /api/v1/admin/models`. */
export async function getModels(page: Page): Promise<Record<string, string>> {
  const response = await page.request.get("/api/v1/admin/models");
  if (!response.ok()) throw new Error(`GET /api/v1/admin/models -> HTTP ${response.status()}`);
  return ((await response.json()) as { models: Record<string, string> }).models;
}

// --- Sprint-3 views: label pools, labels, review pages (T38 spec) ----------------------------

export interface LabelPoolView {
  id: string;
  name: string;
  description: string | null;
  guidance: string | null;
  max_labels_per_paper: number;
  version: number;
  archived_at: string | null;
  label_count: number;
  created_at: string;
  updated_at: string;
}

export interface LabelView {
  id: string;
  pool_id: string;
  name: string;
  description: string | null;
  created_by: "llm" | "user";
  created_from_paper_id: string | null;
  merged_into: string | null;
  aliases: string[];
  paper_count: number;
  created_at: string;
  updated_at: string;
}

/** `GET /api/v1/label-pools` (active pools first). */
export async function listLabelPools(page: Page): Promise<LabelPoolView[]> {
  const response = await page.request.get("/api/v1/label-pools");
  if (!response.ok()) throw new Error(`GET /api/v1/label-pools -> HTTP ${response.status()}`);
  return ((await response.json()) as { items: LabelPoolView[] }).items;
}

/** `GET /api/v1/label-pools/{pool_id}/labels` — one pool's labels (counts, creator, aliases). */
export async function getPoolLabels(page: Page, poolId: string): Promise<LabelView[]> {
  const response = await page.request.get(`/api/v1/label-pools/${poolId}/labels`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/label-pools/${poolId}/labels -> HTTP ${response.status()}`);
  }
  return ((await response.json()) as { items: LabelView[] }).items;
}

/** `GET /api/v1/labels/recent?limit=100` — the recently-created-labels feed, newest first. */
export async function getRecentLabels(page: Page): Promise<LabelView[]> {
  const response = await page.request.get("/api/v1/labels/recent?limit=100");
  if (!response.ok()) throw new Error(`GET /api/v1/labels/recent -> HTTP ${response.status()}`);
  return ((await response.json()) as { items: LabelView[] }).items;
}

export interface LabeledPaperEntryView {
  paper: PaperListItem;
  source: "llm" | "human";
  confidence: number | null;
  rationale: string | null;
  basis: "full_text" | "abstract" | null;
  rejected: boolean;
}

export interface LabelDetailView {
  label: LabelView;
  papers: LabeledPaperEntryView[];
  next_cursor: string | null;
}

/** `GET /api/v1/labels/{label_id}` — the label with its papers. */
export async function getLabelDetail(page: Page, labelId: string): Promise<LabelDetailView> {
  const response = await page.request.get(`/api/v1/labels/${labelId}?limit=200`);
  if (!response.ok()) throw new Error(`GET /api/v1/labels/${labelId} -> HTTP ${response.status()}`);
  return (await response.json()) as LabelDetailView;
}

export interface ReviewPageView {
  label_id: string;
  content_md: string;
  updated_at: string;
  updated_by: "llm" | "user";
  updated_by_user_id: string | null;
  updated_by_model: string | null;
  last_built_at: string | null;
  built_through: string | null;
  last_full_build_at: string | null;
  papers_at_full_build: number | null;
  needs_full_rebuild: boolean;
  pending_papers: number;
}

/** `GET /api/v1/labels/{label_id}/review` — the live review page. */
export async function getReviewPage(page: Page, labelId: string): Promise<ReviewPageView> {
  const response = await page.request.get(`/api/v1/labels/${labelId}/review`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/labels/${labelId}/review -> HTTP ${response.status()}`);
  }
  return (await response.json()) as ReviewPageView;
}

export interface ReviewRevisionView {
  id: string;
  label_id: string;
  author: "llm" | "user";
  user_id: string | null;
  trigger: "nightly" | "manual" | "auto_full" | "merge" | "edit" | "restore";
  model: string | null;
  created_at: string;
  content_md?: string;
}

/** `GET /api/v1/labels/{label_id}/review/revisions` — the history, newest first. */
export async function getReviewRevisions(page: Page, labelId: string): Promise<ReviewRevisionView[]> {
  const response = await page.request.get(`/api/v1/labels/${labelId}/review/revisions?limit=100`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/labels/${labelId}/review/revisions -> HTTP ${response.status()}`);
  }
  return ((await response.json()) as { items: ReviewRevisionView[] }).items;
}

/**
 * Poll the paper detail until the paper is `ready` with its analysis `done` (parse + analyze
 * completed), and return the final detail. Generous timeout: the queue is one-paper-at-a-time
 * and exploration items may run first.
 */
export async function waitForAnalyzed(
  page: Page,
  id: string,
  opts: WaitForOptions,
): Promise<PaperDetailView> {
  let detail: PaperDetailView | null = null;
  await waitFor(
    async () => {
      detail = await getPaperDetail(page, id);
      return detail.status === "ready" && detail.analysis_status === "done";
    },
    opts,
  );
  return detail!;
}

export interface WaitForOptions {
  timeoutMs?: number;
  intervalMs?: number;
  description: string;
}

/** Poll `condition` until it holds; throws with the description on timeout. No fixed sleeps. */
export async function waitFor(
  condition: () => Promise<boolean>,
  opts: WaitForOptions,
): Promise<void> {
  const timeoutMs = opts.timeoutMs ?? 60_000;
  const intervalMs = opts.intervalMs ?? 500;
  const deadline = Date.now() + timeoutMs;
  let lastError: unknown = null;
  while (Date.now() < deadline) {
    try {
      if (await condition()) return;
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  const suffix = lastError instanceof Error ? ` (last error: ${lastError.message})` : "";
  throw new Error(`timed out after ${timeoutMs} ms waiting for: ${opts.description}${suffix}`);
}

/** A buffer that passes the backend's PDF validation: `%PDF-` magic, > 10 KB, PDF mime type. */
export function makePdfBuffer(): Buffer {
  return Buffer.from(`%PDF-1.4\n% paperz e2e upload ${"x".repeat(12_000)}\n%%EOF\n`, "utf-8");
}

// --- Sprint-4 views: annotations API, search API, the stored PDF's text lines (T49) --------

export interface AnnotationAuthorView {
  id: string;
  name: string;
}

export interface AnnotationView {
  id: string;
  paper_id: string;
  artifact_id: string;
  page: number;
  rects: { x0: number; y0: number; x1: number; y1: number }[];
  quote: string;
  note_md: string | null;
  color: string;
  author: AnnotationAuthorView;
  can_edit: boolean;
  can_delete: boolean;
  created_at: string;
  updated_at: string;
}

export interface PaperAnnotationsView {
  current_artifact_id: string | null;
  current: AnnotationView[];
  other_pdfs: AnnotationView[];
}

/** `GET /api/v1/papers/{id}/annotations` (current-PDF and other-PDF groups). */
export async function getPaperAnnotations(
  page: Page,
  paperId: string,
): Promise<PaperAnnotationsView> {
  const response = await page.request.get(`/api/v1/papers/${paperId}/annotations`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/papers/${paperId}/annotations -> HTTP ${response.status()}`);
  }
  return (await response.json()) as PaperAnnotationsView;
}

export interface SnippetSegmentView {
  text: string;
  match: boolean;
}

export interface SearchPassageView {
  kind: "chunk" | "annotation";
  chunk_id: string | null;
  annotation_id: string | null;
  page_from: number | null;
  page_to: number | null;
  snippet: SnippetSegmentView[];
  author?: AnnotationAuthorView | null;
  color?: string | null;
}

export interface SearchResultView {
  paper: PaperListItem;
  score: number;
  matched_by: string[];
  passages: SearchPassageView[];
}

export interface SearchResponseView {
  results: SearchResultView[];
  total: number;
  limit: number;
  offset: number;
  mode_used: string;
  degraded?: string | null;
}

/** `GET /api/v1/search` through the page's request context (sprint 4, T44). */
export async function searchApi(
  page: Page,
  params: {
    q: string;
    mode?: "hybrid" | "fulltext" | "semantic";
    limit?: number;
    /** Only papers citing this paper id (`cites`). */
    cites?: string;
  },
): Promise<SearchResponseView> {
  const query = new URLSearchParams({ q: params.q });
  if (params.mode !== undefined) query.set("mode", params.mode);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.cites !== undefined) query.set("cites", params.cites);
  const response = await page.request.get(`/api/v1/search?${query.toString()}`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/search?${query} -> HTTP ${response.status()}`);
  }
  return (await response.json()) as SearchResponseView;
}

/**
 * The text lines of the stored PDF served at `/api/v1/files/{artifactId}`, in page order: the
 * synthetic mock PDFs (T49) draw one Helvetica text line per `Tj` operator, so these lines are
 * exactly what the reader's text layer shows and what the parsed chunks contain, page by page.
 */
export async function fetchPdfTextLines(page: Page, artifactId: string): Promise<string[]> {
  const response = await page.request.get(`/api/v1/files/${artifactId}`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/files/${artifactId} -> HTTP ${response.status()}`);
  }
  const raw = (await response.body()).toString("latin1");
  const lines: string[] = [];
  for (const stream of raw.match(/stream\n[\s\S]*?\nendstream/g) ?? []) {
    for (const match of stream.matchAll(/\(((?:[^()\\]|\\.)*)\) Tj/g)) {
      lines.push(match[1].replace(/\\([()\\])/g, "$1"));
    }
  }
  return lines;
}

/**
 * Polls `GET /api/v1/queue` for the whole test and records the sprint invariants: never more
 * than one `running` queue item (although 2 worker replicas run), and never any queue item
 * deeper than `exploration.max_depth` — which `make e2e` pins to 2 on the e2e stack (the seeded
 * default is 1 since C1, migration 0006), so depth-2 items exist and depth 3 is the violation.
 *
 * Depth is tracked on queue *items* (``counts.by_depth`` + ``next_items``), not on papers:
 * depth-2 papers legitimately leave un-enqueued reference stubs at `min_depth = 3` (T7's
 * merged tests pin that), but no depth-3 item may ever be claimed or created.
 */
export class InvariantWatch {
  maxRunning = 0;
  maxItemDepth = -1;
  readonly violations: string[] = [];
  private stopped = false;

  constructor(private readonly page: Page) {}

  async run(): Promise<void> {
    while (!this.stopped) {
      try {
        const queue = await getQueue(this.page);
        const running = queue.counts.by_state["running"] ?? 0;
        this.maxRunning = Math.max(this.maxRunning, running);
        if (running > 1) {
          this.violations.push(`${new Date().toISOString()}: ${running} items running at once`);
        }
        const depths = [
          ...Object.keys(queue.counts.by_depth).map(Number),
          ...queue.next_items.map((item) => item.depth),
        ];
        if (depths.length > 0) this.maxItemDepth = Math.max(this.maxItemDepth, ...depths);
        if (this.maxItemDepth > 2) {
          this.violations.push(
            `${new Date().toISOString()}: queue item at depth ${this.maxItemDepth} (> 2)`,
          );
        }
      } catch {
        // Transient (e.g. mid-navigation): the next poll retries.
      }
      await new Promise((resolve) => setTimeout(resolve, 400));
    }
  }

  stop(): void {
    this.stopped = true;
  }
}
