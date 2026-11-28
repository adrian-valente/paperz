/**
 * Helpers for the T12b Playwright suite: authenticated API access through the page's own
 * request context (session cookie included), event-based waits, a PDF buffer that passes the
 * backend's upload validation, and the invariant watcher that polls `GET /api/v1/queue` for
 * the whole run.
 */

import type { Page } from "@playwright/test";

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

export interface PaperListItem {
  id: string;
  title: string | null;
  status: string;
  pdf_status: string;
  min_depth: number;
  is_seed: boolean;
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
