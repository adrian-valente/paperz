/**
 * Router render helper for the T25 admin-page tests. Kept separate from `admin-test-mocks.ts`
 * because the `vi.mock("@/lib/api")` factory imports the mocks module, and importing the router
 * from there would be circular (router -> pages -> @/lib/api).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { createElement } from "react";
import { render } from "@testing-library/react";

import { createAppRouter } from "@/router";

/** Render the app router at `path` (memory history), like the settings-page tests. */
export function renderAt(path: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  // createElement instead of JSX keeps this helper a plain .ts module (react-refresh lint).
  render(
    createElement(QueryClientProvider, { client: queryClient }, createElement(RouterProvider, { router })),
  );
  return router;
}
