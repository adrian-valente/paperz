/**
 * R1 tests for the References list on the paper page (`citations.tsx`): an unresolved edge with
 * a title (`raw_title`) renders the title in place of the paper title (not a link), a muted
 * "unresolved" badge with its tooltip, the authors · year · venue line, and a link button — the
 * reference's `raw_url` when present (new tab, noopener), otherwise a Google Scholar title
 * search; the full raw string stays behind a "show raw" toggle. Without a usable title the edge
 * keeps the old rendering ("Unresolved reference" + raw text). Resolved edges are unchanged
 * (link to the paper page). The API client is mocked with the in-memory fake backend.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { CitationList } from "@/components/papers/citations";
import { installDomStubs, installFakeBackend, makeDetail } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

const UNRESOLVED_TOOLTIP =
  "Not found in Semantic Scholar or Crossref; shown as written in this paper's reference list";

const CITING = makeDetail({ id: "paper-1", title: "The citing paper" });
const CITED = makeDetail({ id: "cited-1", title: "Deep Residual Learning" });

const CLIP_RAW =
  "Alec Radford, Jong Wook Kim, Ilya Sutskever. " +
  "Learning transferable visual models from natural language supervision. (2021). " +
  "International Conference on Machine Learning (ICML)";
const CLIP_TITLE = "Learning transferable visual models from natural language supervision";

function renderList(direction: "out" | "in" = "out") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => (
      <QueryClientProvider client={queryClient}>
        <CitationList paperId="paper-1" direction={direction} />
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  render(<RouterProvider router={router} />);
}

async function waitForList() {
  await waitFor(() => expect(screen.getAllByRole("listitem").length).toBeGreaterThan(0));
}

describe("CitationList — unresolved references by title (R1)", () => {
  it("renders an unresolved edge by its title with badge, raw_url link, meta line and collapsed raw", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [
        [
          "paper-1",
          null,
          {
            raw_reference: CLIP_RAW,
            raw_title: CLIP_TITLE,
            raw_year: 2021,
            raw_authors: "A. Radford, J. W. Kim et al.",
            raw_venue: "International Conference on Machine Learning (ICML)",
            raw_url: "https://openreview.net/forum?id=abc123",
          },
        ],
      ],
    });
    renderList();
    await waitForList();

    // The title is shown in place of the paper title, and is NOT a link to a paper page.
    const title = screen.getByText(CLIP_TITLE);
    expect(title.closest("a")).toBeNull();

    // The muted "unresolved" badge with its tooltip.
    const badge = screen.getByText("unresolved");
    expect(badge).toHaveAttribute("title", UNRESOLVED_TOOLTIP);

    // The link button opens the reference's own URL in a new tab, with noopener.
    const link = screen.getByRole("link", { name: /open the reference's link/i });
    expect(link).toHaveAttribute("href", "https://openreview.net/forum?id=abc123");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");

    // Second line: authors · year · venue.
    expect(
      screen.getByText("A. Radford, J. W. Kim et al. · 2021 · International Conference on Machine Learning (ICML)"),
    ).toBeInTheDocument();

    // The full raw string is collapsed behind a toggle.
    expect(screen.queryByText(CLIP_RAW)).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "show raw" }));
    expect(screen.getByText(CLIP_RAW)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "hide raw" }));
    expect(screen.queryByText(CLIP_RAW)).not.toBeInTheDocument();
  });

  it("falls back to a Google Scholar title search when the reference has no URL", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [
        [
          "paper-1",
          null,
          {
            raw_reference: CLIP_RAW,
            raw_title: CLIP_TITLE,
            raw_year: 2021,
            raw_authors: "A. Radford, J. W. Kim et al.",
          },
        ],
      ],
    });
    renderList();
    await waitForList();

    const link = screen.getByRole("link", { name: /search/i });
    expect(link).toHaveAttribute(
      "href",
      `https://scholar.google.com/scholar?q=${encodeURIComponent(CLIP_TITLE)}`,
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(screen.getByText(CLIP_TITLE).closest("a")).toBeNull();
    expect(screen.getByText("unresolved")).toBeInTheDocument();
  });

  it("R6: shows the raw text as the title when the unresolved edge has nothing better", async () => {
    const junk = "We provide examples of the pre-training tasks in the following";
    installFakeBackend({
      papers: [CITING],
      citations: [["paper-1", null, { raw_reference: junk, raw_title: null }]],
    });
    renderList();
    await waitForList();

    // R6: never "Unresolved reference" when anything is known — the raw string is shown as the
    // title (bold), with the unresolved badge and the scholar search link.
    expect(screen.queryByText("Unresolved reference")).not.toBeInTheDocument();
    expect(screen.getByText(junk).className).toContain("font-medium");
    expect(screen.getByText("unresolved")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /search/i })).toBeInTheDocument();
  });

  it("R6: prefers the server-side display_title for an unresolved edge", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [
        ["paper-1", null, { raw_reference: "raw…", raw_title: null, display_title: "Shown title" }],
      ],
    });
    renderList();
    await waitForList();

    expect(screen.getByText("Shown title").className).toContain("font-medium");
    expect(screen.getByText("unresolved")).toBeInTheDocument();
  });

  it("still links resolved edges to the paper page", async () => {
    installFakeBackend({
      papers: [CITING, CITED],
      citations: [["paper-1", "cited-1", {}]],
    });
    renderList();
    await waitForList();

    const link = screen.getByRole("link", { name: "Deep Residual Learning" });
    expect(link).toHaveAttribute("href", "/papers/cited-1");
    expect(screen.queryByText("unresolved")).not.toBeInTheDocument();
  });
});
