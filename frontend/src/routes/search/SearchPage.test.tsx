/**
 * Search page tests (objective 4, T46): with `GET /api/v1/search` and the papers/labels APIs
 * mocked (`@/lib/api`), the page — all state in the URL — sends the right query params for every
 * URL param, debounces the query box into the URL, renders result cards with snippet marks and
 * reader deep links, and shows the help / loading / empty / degraded / 503 / error states, the
 * filter controls (which push to the URL) and pagination.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  TEST_USER,
} from "@/components/papers/test-mocks";
import {
  installSearchApi,
  lastSearchQuery,
  makeSearchResponse,
  type SearchDb,
} from "@/components/search/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const CITED = makeDetail({ id: "paper-9", title: "The Cited Paper" });

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

function locationSearch(router: ReturnType<typeof renderAt>): Record<string, unknown> {
  return router.state.location.search as Record<string, unknown>;
}

let db: SearchDb;

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [CITED] });
  db = { response: makeSearchResponse(), calls: [] };
  installSearchApi(db);
});

describe("SearchPage — query params and empty query", () => {
  it("shows the syntax help and does not call the API for an empty query", async () => {
    renderAt("/search");
    expect(await screen.findByTestId("search-help")).toBeInTheDocument();
    expect(screen.getByText(/"exact phrase"/)).toBeInTheDocument();
    expect(db.calls).toEqual([]);
  });

  it("maps every URL param to the API query params (page 3 → limit 20, offset 40)", async () => {
    renderAt(
      "/search?q=attention&mode=fulltext&scope=all&type=method&label=label-1&pool=pool-1" +
        "&yearFrom=2016&yearTo=2020&status=ready&cites=paper-9&citationType=uses_data&page=3",
    );
    await screen.findByTestId("search-results");
    expect(lastSearchQuery(db)).toEqual({
      q: "attention",
      mode: "fulltext",
      scope: "all",
      type: "method",
      label_id: "label-1",
      pool_id: "pool-1",
      year_from: 2016,
      year_to: 2020,
      status: "ready",
      cites: "paper-9",
      citation_type: "uses_data",
      limit: 20,
      offset: 40,
    });
  });

  it("debounces the query box into the URL (replace) and then searches", async () => {
    const router = renderAt("/search");
    expect(await screen.findByTestId("search-help")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Query"), "attention");
    await waitFor(() => expect(locationSearch(router).q).toBe("attention"), { timeout: 3000 });
    await waitFor(() => expect(lastSearchQuery(db).q).toBe("attention"));
    expect(await screen.findByTestId("search-results")).toBeInTheDocument();
  });
});

describe("SearchPage — results", () => {
  it("renders one card per result with the count, snippet marks and reader links", async () => {
    renderAt("/search?q=attention");
    const results = await screen.findByTestId("search-results");
    expect(screen.getByText("1 result · page 1 of 1")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Attention Is All You Need" }),
    ).toHaveAttribute("href", "/papers/paper-1");
    const mark = screen.getByText("attention");
    expect(mark.tagName).toBe("MARK");
    const passageLink = screen.getByRole("link", { name: /We show that/ });
    const href = decodeURIComponent((passageLink.getAttribute("href") ?? "").replaceAll("+", " "));
    expect(href).toContain("/papers/paper-1/read?");
    expect(href).toContain("page=4");
    expect(href).toContain("q=We show that attention is all you need.");
    expect(results).toBeInTheDocument();
  });

  it("shows the empty state when nothing matches", async () => {
    db.response = makeSearchResponse({ results: [], total: 0 });
    renderAt("/search?q=nothing-matches");
    expect(await screen.findByTestId("search-empty")).toBeInTheDocument();
    expect(screen.getByText(/No paper matches/)).toBeInTheDocument();
  });

  it("shows a non-blocking notice when the response is degraded", async () => {
    db.response = makeSearchResponse({
      mode_used: "fulltext",
      degraded: "no embedding key configured",
    });
    renderAt("/search?q=attention");
    const notice = await screen.findByTestId("search-degraded");
    expect(notice).toHaveTextContent("Semantic search unavailable");
    expect(notice).toHaveTextContent("Showing text matches only — no embedding key configured");
    // Non-blocking: the results still render.
    expect(await screen.findByTestId("search-results")).toBeInTheDocument();
  });
});

describe("SearchPage — error states", () => {
  it("503 for mode=semantic shows an error with a button that switches to hybrid", async () => {
    db.error = { status: 503, detail: "semantic search needs a query embedding" };
    const router = renderAt("/search?q=attention&mode=semantic");
    const alert = await screen.findByTestId("search-503");
    expect(alert).toHaveTextContent("semantic search needs a query embedding");
    db.error = null;
    const callsBefore = db.calls.length;
    await userEvent.click(screen.getByRole("button", { name: "Switch to hybrid search" }));
    // Hybrid is the API default, so the URL drops mode=… and the refetch runs without it.
    await waitFor(() => expect(locationSearch(router).mode).toBeUndefined());
    await waitFor(() => expect(db.calls.length).toBeGreaterThan(callsBefore));
    expect(lastSearchQuery(db).mode).toBeUndefined();
    expect(await screen.findByTestId("search-results")).toBeInTheDocument();
  });

  it("other errors show the message with a retry button that refetches", async () => {
    db.error = { status: 500, detail: "database is down" };
    renderAt("/search?q=attention");
    const alert = await screen.findByTestId("search-error");
    expect(alert).toHaveTextContent("database is down");
    const callsBefore = db.calls.length;
    db.error = null;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(db.calls.length).toBeGreaterThan(callsBefore));
    expect(await screen.findByTestId("search-results")).toBeInTheDocument();
  });
});

describe("SearchPage — filters push to the URL", () => {
  it("the mode toggle sets mode in the URL and re-searches with it", async () => {
    const router = renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    await userEvent.click(screen.getByRole("tab", { name: "Text" }));
    await waitFor(() => expect(locationSearch(router).mode).toBe("fulltext"));
    await waitFor(() => expect(lastSearchQuery(db).mode).toBe("fulltext"));
  });

  it("the include-references toggle sets scope=all", async () => {
    const router = renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    await userEvent.click(screen.getByLabelText("Include references"));
    await waitFor(() => expect(locationSearch(router).scope).toBe("all"));
    await waitFor(() => expect(lastSearchQuery(db).scope).toBe("all"));
  });

  it("the status select sets status and resets the page", async () => {
    const router = renderAt("/search?q=attention&page=2");
    await screen.findByTestId("search-results");
    await userEvent.click(screen.getByRole("combobox", { name: "Status" }));
    await userEvent.click(screen.getByRole("option", { name: "Ready" }));
    await waitFor(() => expect(locationSearch(router).status).toBe("ready"));
    expect(locationSearch(router).page).toBeUndefined();
    await waitFor(() => expect(lastSearchQuery(db).status).toBe("ready"));
  });

  it("shows a removable 'Citing: <title>' chip with a citation-type select when cites is set", async () => {
    const router = renderAt("/search?q=attention&cites=paper-9&citationType=uses_data");
    const chip = await screen.findByTestId("cites-chip");
    await waitFor(() => expect(chip).toHaveTextContent("Citing: The Cited Paper"));
    await waitFor(() => expect(lastSearchQuery(db).cites).toBe("paper-9"));
    expect(lastSearchQuery(db).citation_type).toBe("uses_data");
    await userEvent.click(screen.getByRole("button", { name: "Remove the citing-paper filter" }));
    await waitFor(() => expect(locationSearch(router).cites).toBeUndefined());
    expect(locationSearch(router).citationType).toBeUndefined();
  });
});

describe("SearchPage — pagination", () => {
  it("Previous/Next page through the URL (page → offset) with the total", async () => {
    db.response = makeSearchResponse({ total: 45 });
    const router = renderAt("/search?q=attention");
    expect(await screen.findByText("45 results · page 1 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(locationSearch(router).page).toBe(2));
    await waitFor(() => expect(lastSearchQuery(db).offset).toBe(20));
    expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(locationSearch(router).page).toBeUndefined());
    await waitFor(() => expect(lastSearchQuery(db).offset).toBe(0));
  });
});
