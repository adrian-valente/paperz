/**
 * Citation-context page links (planning T43): in the paper page's references / cited-by hover
 * cards, a context with a page renders "p. N" as a link to the reader of the **citing** paper —
 * the paper whose text contains the sentence. `edge.citing` is always the in-library citing
 * paper, so for `direction=out` (this paper's references) the link goes to this paper's reader,
 * and for `direction=in` (cited-by) to the other paper's reader — both covered here. The link
 * carries `?page=N&q=<sentence>` so the reader scrolls there and flashes the passage.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { CitationContexts } from "@/components/papers/citation-types";
import { installDomStubs, makeCitationEdge, makeListItem } from "@/components/papers/test-mocks";
import type { CitationEdge } from "@/components/papers/use-papers";

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

function renderWithRouter(edge: CitationEdge) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => (
      <QueryClientProvider client={queryClient}>
        <CitationContexts edge={edge} />
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  return render(<RouterProvider router={router} />);
}

const SENTENCE = "Following He et al. (2016), we use residual connections in all experiments.";

async function openContexts(edge: CitationEdge): Promise<HTMLElement> {
  renderWithRouter(edge);
  await userEvent.hover(await screen.findByRole("button", { name: /citation context/ }));
  return screen.getByRole("link", { name: "p. 4" });
}

describe("citation context page links", () => {
  it("references (direction=out): the link opens this paper's reader at the context page", async () => {
    const thisPaper = makeListItem({ id: "paper-a", title: "This paper" });
    const edge = makeCitationEdge(thisPaper, {
      id: "citation-out",
      kind: "library",
      cited: makeListItem({ id: "ref-1" }),
      context_details: [{ sentence: SENTENCE, section_kind: "methods", page: 4 }],
    });
    const link = await openContexts(edge);
    expect(link.getAttribute("href")).toContain("/papers/paper-a/read");
    const url = new URL(link.getAttribute("href") ?? "", "http://localhost");
    expect(url.searchParams.get("page")).toBe("4");
    expect(url.searchParams.get("q")).toBe(SENTENCE);
  });

  it("cited-by (direction=in): the link opens the citing (other) paper's reader", async () => {
    const otherPaper = makeListItem({ id: "paper-b", title: "The other paper that cites this one" });
    const edge = makeCitationEdge(otherPaper, {
      id: "citation-in",
      kind: "library",
      cited: makeListItem({ id: "paper-a" }),
      context_details: [{ sentence: SENTENCE, section_kind: "results", page: 4 }],
    });
    const link = await openContexts(edge);
    expect(link.getAttribute("href")).toContain("/papers/paper-b/read");
    const url = new URL(link.getAttribute("href") ?? "", "http://localhost");
    expect(url.searchParams.get("page")).toBe("4");
    expect(url.searchParams.get("q")).toBe(SENTENCE);
  });

  it("renders no page link for a context without a page", async () => {
    const edge = makeCitationEdge(makeListItem({ id: "paper-c" }), {
      context_details: [{ sentence: "A sentence without a page.", section_kind: null, page: null }],
    });
    renderWithRouter(edge);
    await userEvent.hover(await screen.findByRole("button", { name: /citation context/ }));
    expect(await screen.findByText("A sentence without a page.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /^p\. / })).not.toBeInTheDocument();
  });
});
