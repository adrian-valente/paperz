/**
 * Test helper: render a paper-page component inside a memory router (for its `<Link>`s) and a
 * fresh query client, the way the page mounts it.
 */

import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, render } from "@testing-library/react";

export async function renderInRouter(
  ui: ReactElement,
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  const rootRoute = createRootRoute({
    component: () => createElement(QueryClientProvider, { client: queryClient }, ui),
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  const view = render(createElement(RouterProvider, { router }));
  await act(async () => {
    await router.load();
  });
  return { ...view, router, queryClient };
}
