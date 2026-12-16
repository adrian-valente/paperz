/**
 * Helpers for the Playwright suite: typed API reads through the page's own request context
 * (session cookie included), the shared UI bootstrap (admin setup, add-paper dialog), event-based
 * waits, a PDF buffer that passes the backend's upload validation, and the invariant watcher that
 * polls `GET /api/v1/queue` for the whole run.
 */

import { expect, type Page } from "@playwright/test";

export interface QueueItemView {
  id: string;
  state: string;
  priority: number;
  current_step: string | null;
  paper: { id: string; title: string | null; in_library: boolean };
}

export interface QueueOverview {
  paused: boolean;
  running: QueueItemView | null;
  counts: { by_state: Record<string, number> };
  next_items: QueueItemView[];
}

export interface PaperLabelChipView {
  id: string;
  name: string;
}

export interface PaperListItem {
  id: string;
  title: string | null;
  status: string;
  pdf_status: string;
  in_library: boolean;
  citation_key: string | null;
  /** The row's compact label chips. */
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

// --- Shared UI bootstrap: admin session, add-paper dialog ------------------------------------

/** The admin account the specs bootstrap through `/setup` (first signup becomes admin). */
const E2E_ADMIN = {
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
  // Fill only once the freshly opened dialog shows an empty field, and check the value took:
  // filling while the dialog is still mounting once left the previous identifier in place, and
  // the submit sent it again.
  const input = addDialog.getByLabel("Identifier or URL");
  await expect(input).toHaveValue("");
  await input.fill(identifier);
  await expect(input).toHaveValue(identifier);
  await addDialog.getByRole("button", { name: "Add paper" }).click();
  const resultLink = addDialog.getByRole("link", { name: /^Open / });
  await expect(resultLink).toBeVisible({ timeout: 30_000 });
  await expect(addDialog.getByText("Added to your library")).toBeVisible();
  const paperHref = await resultLink.getAttribute("href");
  expect(paperHref).toMatch(/^\/papers\//);
  await page.keyboard.press("Escape");
  await expect(addDialog).toBeHidden();
  return paperHref!.split("/").pop()!;
}

// --- Paper analysis outputs, citations, graph, admin ----------------------------------------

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
  source: "llm" | "human";
  confidence: number | null;
  rationale: string | null;
  basis: "full_text" | "abstract" | null;
  rejected: boolean;
}

export interface PaperDetailView extends Omit<PaperListItem, "labels"> {
  abstract: string | null;
  classification: ClassificationView | null;
  summary: SummaryView | null;
  artifacts: ArtifactView[];
  artifacts_by_kind: Record<string, ArtifactView[]>;
  analysis_status: "not_started" | "running" | "done" | "stale" | "failed";
  queue: { item_id: string; state: string; current_step: string | null } | null;
  /** The paper's labels (one flat list). */
  labels: PaperLabelView[];
  /** The stored PDF the reader opens, when the paper has one. */
  reader: { artifact_id: string; mime: string; page_count: number | null } | null;
  /** The paper's annotation count (the paper page's "Annotations (N)"). */
  annotation_count: number | null;
  /** Aggregate counts of the paper's references (the References row's preview). */
  reference_counts: ReferenceCountsView | null;
}

export interface ReferenceCountsView {
  total?: number;
  linked?: number;
  in_library?: number;
  unprocessed?: number;
  unresolved?: number;
  web?: number;
  searching?: number;
  by_type?: Record<string, number>;
}

/** `GET /api/v1/papers/{id}` (full detail, with the analysis outputs). */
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
  kind: "library" | "stub" | "unresolved" | "web";
  cited: { id: string; title: string | null } | null;
  /** The citing paper (the list row; present for both directions). */
  citing: { id: string; title: string | null; in_library: boolean };
  contexts: string[];
  context_details: { sentence: string; section_kind: string | null; page: number | null }[];
  types: CitationTypeAssignmentView[];
  human_override: boolean;
  llm_suggestion: CitationTypeAssignmentView[];
  /** Raw edges only: what the citing paper wrote, and the background search's state. */
  display_title: string | null;
  raw_title: string | null;
  raw_reference: string | null;
  raw_authors: string | null;
  raw_year: number | null;
  raw_venue: string | null;
  raw_url: string | null;
  /** True while the background `reference-search` job is still looking the edge up. */
  search_pending: boolean;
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
  /** The node's effective label ids (for the highlight control). */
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

// --- The label vocabulary, labelling settings, review pages ----------------------------------

export interface LabelView {
  id: string;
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

export interface LabellingView {
  guidance: string;
  max_labels_per_paper: number;
  version: number;
  library_papers: number;
  current_papers: number;
}

/** `GET /api/v1/labels?limit=200[&q=…&sort=…]` — the whole vocabulary. */
export async function listLabels(page: Page, extraQuery = ""): Promise<LabelView[]> {
  const response = await page.request.get(`/api/v1/labels?limit=200${extraQuery}`);
  if (!response.ok()) throw new Error(`GET /api/v1/labels -> HTTP ${response.status()}`);
  return ((await response.json()) as { items: LabelView[] }).items;
}

/** `GET /api/v1/labelling` — the guidance, budget, version and coverage. */
export async function getLabelling(page: Page): Promise<LabellingView> {
  const response = await page.request.get("/api/v1/labelling");
  if (!response.ok()) throw new Error(`GET /api/v1/labelling -> HTTP ${response.status()}`);
  return (await response.json()) as LabellingView;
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
 * completed), and return the final detail. Pass a generous timeout: the queue runs one paper at a
 * time, so previously added papers may still be processing.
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

// --- Annotations, search, the stored PDF's text lines ------------------------------------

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

/** `GET /api/v1/search` through the page's request context. */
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
 * synthetic mock PDFs draw one Helvetica text line per `Tj` operator, so these lines are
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
 * Polls `GET /api/v1/queue` for the whole test and records the queue invariants: never more
 * than one `running` queue item (although 2 worker replicas run), and never a queue item for a
 * paper that is not in the library — only papers the user added are ever processed, so a
 * reference never gets a queue item.
 */
export class InvariantWatch {
  maxRunning = 0;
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
        const items = [queue.running, ...queue.next_items].filter((item) => item !== null);
        for (const item of items) {
          if (!item.paper.in_library) {
            this.violations.push(
              `${new Date().toISOString()}: queue item for a paper not in the library (${item.paper.id})`,
            );
          }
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

// --- Chat (sprint 7) ---------------------------------------------------------------------------

export interface ChatCitationView {
  citation_key: string;
  paper_id: string | null;
  page_from: number | null;
  page_to: number | null;
  status: "verified" | "page_unverified" | "unknown";
}

export interface ToolActivityView {
  call_id: string;
  name: string;
  label: string;
  summary: string;
  is_error: boolean;
  duration_ms: number;
}

export interface ChatMessageView {
  id: string;
  turn_id: string;
  role: "user" | "assistant";
  content_md: string;
  status: "running" | "completed" | "cancelled" | "budget_exhausted" | "failed" | null;
  citations: Record<string, ChatCitationView>;
  tool_activity: ToolActivityView[];
  cost_usd: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  created_at: string;
}

export interface ChatProposalView {
  id: string;
  paper: PaperListItem;
  mode: "append" | "replace";
  text: string;
  status: "pending" | "confirmed" | "rejected";
  created_at: string;
}

export interface ChatConversationView {
  id: string;
  scope: "paper" | "library";
  paper: PaperListItem | null;
  title: string;
  created_at: string;
  updated_at: string;
  last_message_preview: string | null;
  total_cost_usd: number;
  message_count: number;
}

export interface ChatConversationDetailView {
  conversation: ChatConversationView;
  messages: ChatMessageView[];
  pending_proposals: ChatProposalView[];
  running_turn_id: string | null;
}

/** `GET /api/v1/chat/conversations?limit=100[&scope=…&paper_id=…]`. */
export async function listChatConversations(
  page: Page,
  extraQuery = "",
): Promise<{ items: ChatConversationView[]; next_cursor: string | null }> {
  const response = await page.request.get(`/api/v1/chat/conversations?limit=100${extraQuery}`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/chat/conversations -> HTTP ${response.status()}`);
  }
  return (await response.json()) as { items: ChatConversationView[]; next_cursor: string | null };
}

/** `GET /api/v1/chat/conversations/{id}` — the messages, pending proposals, running turn. */
export async function getChatConversation(page: Page, id: string): Promise<ChatConversationDetailView> {
  const response = await page.request.get(`/api/v1/chat/conversations/${id}`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/chat/conversations/${id} -> HTTP ${response.status()}`);
  }
  return (await response.json()) as ChatConversationDetailView;
}

/** `GET /api/v1/papers/{id}/notes` — the caller's own note on the paper. */
export async function getPaperNote(
  page: Page,
  paperId: string,
): Promise<{ note_md: string | null; updated_at: string | null }> {
  const response = await page.request.get(`/api/v1/papers/${paperId}/notes`);
  if (!response.ok()) {
    throw new Error(`GET /api/v1/papers/${paperId}/notes -> HTTP ${response.status()}`);
  }
  return (await response.json()) as { note_md: string | null; updated_at: string | null };
}

/**
 * `POST /api/v1/auth/tokens` — a personal API token; returns its id and the full secret (shown
 * once). Revoke it with `revokeApiToken` when the test is done.
 */
export async function createApiToken(
  page: Page,
  name: string,
): Promise<{ id: string; token: string }> {
  const response = await page.request.post("/api/v1/auth/tokens", {
    data: { name },
    headers: await csrfHeaders(page),
  });
  if (!response.ok()) {
    throw new Error(`POST /api/v1/auth/tokens -> HTTP ${response.status()}`);
  }
  return (await response.json()) as { id: string; token: string };
}

/** `DELETE /api/v1/auth/tokens/{token_id}` — revoke a personal API token (204). */
export async function revokeApiToken(page: Page, tokenId: string): Promise<void> {
  const response = await page.request.delete(`/api/v1/auth/tokens/${tokenId}`, {
    headers: await csrfHeaders(page),
  });
  if (response.status() !== 204) {
    throw new Error(`DELETE /api/v1/auth/tokens/${tokenId} -> HTTP ${response.status()}`);
  }
}

/** A session-authenticated write echoes the CSRF cookie (double submit). */
export async function csrfHeaders(page: Page): Promise<Record<string, string>> {
  const csrf = (await page.context().cookies()).find((cookie) => cookie.name === "csrftoken")?.value ?? "";
  return { "X-CSRF-Token": csrf };
}
