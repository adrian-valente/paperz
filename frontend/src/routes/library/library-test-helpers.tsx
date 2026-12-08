/**
 * Shared helpers of the library and Needs PDF page tests: render the app router at a path, read
 * the last `GET /api/v1/papers` query and the router's search params, serve
 * `GET /api/v1/papers/counts` next to `installFakeBackend`, and find the reading list's rows.
 * The tests mock `@/lib/api` with `mockApi` themselves (`vi.mock` is hoisted per file).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";

import { mockApi, ok } from "@/components/papers/test-mocks";
import type { LibraryCounts } from "@/lib/use-library-counts";
import { createAppRouter } from "@/router";

export function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router, queryClient };
}

/** Every `GET /api/v1/papers` call's query parameters, oldest first. */
export function listQueries(): Record<string, unknown>[] {
  return mockApi.GET.mock.calls
    .filter(([path]) => path === "/api/v1/papers")
    .map((call) => (call[1] as { params: { query: Record<string, unknown> } }).params.query);
}

/** The last `GET /api/v1/papers` call's query parameters. */
export function lastListQuery(): Record<string, unknown> {
  const queries = listQueries();
  return queries[queries.length - 1] ?? {};
}

/** The router's current URL search params. */
export function currentSearch(router: ReturnType<typeof renderAt>["router"]): Record<string, unknown> {
  return router.state.location.search as Record<string, unknown>;
}

/** Answers `GET /api/v1/papers/counts` in front of the installed fake backend. */
export function serveCounts(counts: LibraryCounts): void {
  const base = mockApi.GET.getMockImplementation() as
    | ((path: string, options?: unknown) => Promise<unknown>)
    | undefined;
  mockApi.GET.mockImplementation((path: string, options?: unknown) =>
    path === "/api/v1/papers/counts"
      ? Promise.resolve(ok(counts))
      : (base?.(path, options) ?? Promise.resolve(ok({}))),
  );
}

/** The reading list (named "Papers" on the library). */
export async function findList(name = "Papers"): Promise<HTMLElement> {
  return screen.findByRole("list", { name });
}

/** The paper row whose title is `title` (rows are named by their title). */
export async function findRow(title: string | RegExp): Promise<HTMLElement> {
  return screen.findByRole("listitem", { name: title });
}

/** The view's title ("All papers", "Seeds", a label), the visible heading under the page's
 * (visually hidden) "Library" h1. */
export async function findViewTitle(name: string): Promise<HTMLElement> {
  return screen.findByRole("heading", { level: 2, name });
}

/** The count next to the view title ("452 papers"), once it is shown. */
export async function headerCount(): Promise<HTMLElement> {
  const title = await screen.findByRole("heading", { level: 2 });
  const count = title.nextElementSibling;
  if (!(count instanceof HTMLElement)) throw new Error("no count next to the title");
  return count;
}

/** The visible text of a row's meta line. */
export function metaText(row: HTMLElement): string {
  const id = row.getAttribute("aria-describedby");
  const meta = id === null ? null : row.ownerDocument.getElementById(id);
  return meta?.textContent ?? "";
}
