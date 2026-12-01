/**
 * Render helpers for the T35 labels/reviews tests. `renderAt` mounts the real app router at a
 * path (like the admin tests); `renderWithProviders` mounts a bare element inside a minimal
 * router + QueryClient so components that use `Link` (citation cards, label links) work in
 * isolated component tests. Kept separate from `test-mocks.ts` because the `vi.mock("@/lib/api")`
 * factory imports the mocks module and importing the router from there would be circular.
 *
 * createElement instead of JSX keeps this helper a plain .ts module (react-refresh lint).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { createElement, type ReactElement } from "react";
import { render } from "@testing-library/react";

import { createAppRouter } from "@/router";

export function makeQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

/** Render the app router at `path` (memory history), like the settings/library page tests. */
export function renderAt(path: string) {
  const queryClient = makeQueryClient();
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    createElement(QueryClientProvider, { client: queryClient }, createElement(RouterProvider, { router })),
  );
  return router;
}

/**
 * Render a bare element with QueryClient + router context (for `Link`), at the memory-history
 * path "/". Returns the query client so tests can inspect/invalidate the cache.
 */
export function renderWithProviders(ui: ReactElement) {
  const queryClient = makeQueryClient();
  // Mutable holder so tests can swap the rendered element (simulating a refetched prop).
  let current = ui;
  const rootRoute = createRootRoute({
    component: function TestRoot() {
      return createElement(QueryClientProvider, { client: queryClient }, current, createElement(Outlet));
    },
  });
  const indexRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: () => null,
  });
  const router = createRouter({ routeTree: rootRoute.addChildren([indexRoute]) });
  const utils = render(createElement(RouterProvider, { router }));
  return {
    queryClient,
    router,
    /** Re-render with a different element (e.g. the page prop after an SSE refetch). */
    rerender: (next: ReactElement) => {
      current = next;
      utils.rerender(createElement(RouterProvider, { router }));
    },
  };
}
