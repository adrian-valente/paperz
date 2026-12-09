import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";

import { cn } from "@/lib/utils";
import { createAppRouter } from "@/router";

function renderAt(path: string) {
  const queryClient = new QueryClient();
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

describe("route tree", () => {
  it.each([
    ["/library", "Library"],
    ["/queue", "Activity"],
    ["/needs-pdf", "Needs PDF"],
    ["/papers/123", "Paper"],
    ["/settings", "Settings"],
    ["/login", "Log in"],
    ["/invite/abc", "Accept invite"],
    ["/graph", "Graph"],
    ["/graph?center=123&hops=2", "Graph"],
    ["/admin/taxonomy", "Taxonomy"],
    ["/admin/prompts", "Prompts"],
    ["/admin/models", "Models"],
    ["/admin/usage", "Activity"], // redirects to /queue?view=usage (sprint 5 S2)
    ["/labels", "Labels"],
    ["/labels/123", "Label"],
    ["/admin/labels", "Label pools"],
    ["/papers/123/read", "Reader"],
    ["/papers/123/read?page=3&q=attention", "Reader"],
    ["/search", "Search"],
    ["/search?q=transformers&mode=fulltext", "Search"],
  ])("renders %s", async (path, heading) => {
    renderAt(path);
    expect(await screen.findByRole("heading", { name: heading })).toBeInTheDocument();
  });

  it("redirects / to /library", async () => {
    const router = renderAt("/");
    expect(await screen.findByRole("heading", { name: "Library" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/library");
  });
});

describe("cn", () => {
  it("merges conflicting tailwind classes", () => {
    const hidden = false;
    expect(cn("p-2", "p-4", hidden && "hidden")).toBe("p-4");
  });
});
