/**
 * Test doubles for the shell tests: a mock of the `@/lib/api` client answering the endpoints the
 * sidebar reads (library counts, the label vocabulary, the queue), and a `matchMedia`
 * stub for the drawer and rail layouts. Wire the mock in with:
 *
 *   vi.mock("@/lib/api", async () => {
 *     const { shellApi } = await import("@/components/layout/shell-test-api");
 *     return { api: shellApi };
 *   });
 *
 * Every other path answers 404, so the page under the shell shows its own error state. The
 * router render helper is in `shell-test-render.ts` (importing the router here would be circular:
 * router → pages → `@/lib/api` → this mock).
 */

import type { components } from "@/api/schema";
import type { User } from "@/api/auth-api";
import { resetSidebarStateCache } from "@/components/layout/sidebar-state";

type LabelOut = components["schemas"]["LabelOut"];
type LibraryCounts = components["schemas"]["LibraryCounts"];
type QueueOverview = components["schemas"]["QueueOverview"];

export const shellApi = {
  GET: vi.fn(),
  POST: vi.fn(),
  PUT: vi.fn(),
  PATCH: vi.fn(),
  DELETE: vi.fn(),
};

export const SHELL_ADMIN: User = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "ada@example.org",
  name: "Ada Lovelace",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

export const SHELL_MEMBER: User = {
  id: "22222222-2222-4222-8222-222222222222",
  email: "bob@example.org",
  name: "Bob",
  role: "member",
  created_at: "2026-11-26T11:00:00Z",
};

export function label(id: string, name: string, overrides: Partial<LabelOut> = {}): LabelOut {
  return {
    id,
    name,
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

export const IDLE_QUEUE: QueueOverview = {
  paused: false,
  paused_reason: null,
  concurrency: 1,
  running: null,
  counts: { by_state: {} },
  next_items: [],
  eta_seconds: null,
  estimated_cost_usd: null,
  paused_sources: [],
};

function ok(data: unknown) {
  return {
    data,
    error: undefined,
    response: new Response(JSON.stringify(data), { status: 200, headers: { "Content-Type": "application/json" } }),
  };
}

function fail(status: number, detail = "not in the shell test backend") {
  return { data: undefined, error: { detail }, response: new Response(JSON.stringify({ detail }), { status }) };
}

export interface ShellBackend {
  /** `undefined`: the counts request never answers (loading). */
  counts?: LibraryCounts | Promise<never>;
  labels?: LabelOut[];
  queue?: QueueOverview;
}

interface CallOptions {
  params?: { path?: Record<string, string>; query?: Record<string, unknown> };
}

export function installShellBackend({ counts, labels = [], queue = IDLE_QUEUE }: ShellBackend = {}) {
  shellApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    switch (path) {
      case "/api/v1/papers/counts":
        if (counts instanceof Promise) return counts;
        return Promise.resolve(counts === undefined ? fail(500, "no counts") : ok(counts));
      case "/api/v1/labels": {
        const query = options?.params?.query ?? {};
        let items = labels.filter((item) => item.merged_into == null);
        if (query.sort === "usage") {
          items = [...items].sort((a, b) => b.paper_count - a.paper_count || a.name.localeCompare(b.name));
        } else {
          items = [...items].sort((a, b) => a.name.localeCompare(b.name));
        }
        return Promise.resolve(ok({ items, total: items.length, next_cursor: null }));
      }
      case "/api/v1/queue":
        return Promise.resolve(ok(queue));
      default:
        return Promise.resolve(fail(404));
    }
  });
}

/**
 * Stub `window.matchMedia` for a window `width` px wide (max-width queries only, which is all
 * the shell uses); `restore()` removes it again.
 */
export function stubWindowWidth(width: number): { restore: () => void } {
  const original = window.matchMedia;
  window.matchMedia = ((query: string) => {
    const match = /max-width:\s*([\d.]+)px/.exec(query);
    const matches = match !== null ? width <= Number(match[1]) : false;
    return {
      matches,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    } as MediaQueryList;
  }) as typeof window.matchMedia;
  return {
    restore: () => {
      window.matchMedia = original;
    },
  };
}

/** Forget the remembered sidebar state between tests. */
export function resetShellState(): void {
  window.localStorage.clear();
  resetSidebarStateCache();
}

/** jsdom lacks a few APIs Radix needs. */
export function installShellDomStubs(): void {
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
