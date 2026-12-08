/**
 * Search page tests (objective 4, T46; sprint 5 A8): with `GET /api/v1/search` and the
 * papers/labels APIs mocked (`@/lib/api`), the page — all state in the URL — sends the right query
 * params for every URL param, debounces the query box into the URL, renders results with snippet
 * marks and reader deep links, and shows the help / loading / empty / degraded / 503 / error
 * states, the one-line summary, the Refine panel (whose controls push to the URL) and
 * pagination.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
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
import { readPaperListContext } from "@/components/papers/paper-list-context";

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
  it("renders one entry per result with the count, snippet marks and reader links", async () => {
    renderAt("/search?q=attention");
    const results = await screen.findByTestId("search-results");
    expect(screen.getByTestId("search-count")).toHaveTextContent("1 result");
    expect(screen.getByTestId("refine-summary")).toHaveTextContent("Hybrid · library · any year");
    // One page: no pagination.
    expect(screen.queryByTestId("search-pagination")).not.toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Attention Is All You Need" }),
    ).toHaveAttribute("href", "/papers/paper-1");
    const mark = screen.getByText("attention");
    expect(mark.tagName).toBe("MARK");
    const passageLink = screen.getByRole("link", { name: "Open at pp. 4–5" });
    const href = decodeURIComponent((passageLink.getAttribute("href") ?? "").replaceAll("+", " "));
    expect(href).toContain("/papers/paper-1/read?");
    expect(href).toContain("page=4");
    expect(href).toContain("q=We show that attention is all you need.");
    expect(results).toBeInTheDocument();
  });

  it("opening a result records the results and the search URL for J / K and the back link", async () => {
    window.sessionStorage.clear();
    const router = renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    await userEvent.click(screen.getByRole("link", { name: "Attention Is All You Need" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/paper-1"));
    expect(readPaperListContext()).toEqual({ ids: ["paper-1"], label: "Search", href: "/search?q=attention" });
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
    expect(notice).toHaveTextContent(
      "Meaning unavailable, showing text matches only — no embedding key configured",
    );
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

/** Unfolds the Refine panel. */
async function openRefine() {
  await userEvent.click(screen.getByRole("button", { name: "Refine" }));
  return screen.findByTestId("search-filters");
}

describe("SearchPage — Refine pushes to the URL", () => {
  it("Refine is folded by default and unfolds Match, Scope and Filters", async () => {
    renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    expect(screen.queryByTestId("search-filters")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refine" })).toHaveAttribute("aria-expanded", "false");
    await openRefine();
    expect(screen.getByRole("button", { name: "Refine" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("radiogroup", { name: "Match" })).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: /Include references/ })).not.toBeChecked();
    for (const name of ["Type", "Label", "Year", "Status"]) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument();
    }
  });

  it("the mode toggle sets mode in the URL and re-searches with it", async () => {
    const router = renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    await openRefine();
    await userEvent.click(screen.getByRole("radio", { name: "Text" }));
    await waitFor(() => expect(locationSearch(router).mode).toBe("fulltext"));
    await waitFor(() => expect(lastSearchQuery(db).mode).toBe("fulltext"));
    expect(screen.getByTestId("refine-summary")).toHaveTextContent("Text · library · any year");
  });

  it("the include-references toggle sets scope=all", async () => {
    const router = renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    await openRefine();
    await userEvent.click(screen.getByRole("switch", { name: /Include references/ }));
    await waitFor(() => expect(locationSearch(router).scope).toBe("all"));
    await waitFor(() => expect(lastSearchQuery(db).scope).toBe("all"));
  });

  it("the status select sets status and resets the page", async () => {
    const router = renderAt("/search?q=attention&page=2");
    await screen.findByTestId("search-results");
    await openRefine();
    await userEvent.click(screen.getByRole("button", { name: "Status" }));
    await userEvent.click(await screen.findByRole("button", { name: "Ready" }));
    await waitFor(() => expect(locationSearch(router).status).toBe("ready"));
    expect(locationSearch(router).page).toBeUndefined();
    await waitFor(() => expect(lastSearchQuery(db).status).toBe("ready"));
    // The active filter is a green pill with a remove button, and the summary says it.
    expect(screen.getByRole("group", { name: "Status filter" })).toHaveTextContent("Status: Ready");
    expect(screen.getByTestId("refine-summary")).toHaveTextContent("Ready");
  });

  it("the type filter sets type; Reset filters keeps only the query", async () => {
    const router = renderAt("/search?q=attention&mode=semantic");
    await screen.findByTestId("search-results");
    await openRefine();
    await userEvent.click(screen.getByRole("button", { name: "Type" }));
    await userEvent.click(await screen.findByRole("button", { name: /Method \/ tool \/ algorithm/ }));
    await waitFor(() => expect(locationSearch(router).type).toBe("method"));
    expect(screen.getByTestId("refine-summary")).toHaveTextContent("Meaning · library · any year · Method");
    await userEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    await waitFor(() => expect(locationSearch(router)).toEqual({ q: "attention" }));
  });

  it("shows a removable 'Citing: <title>' pill with its citation type when cites is set", async () => {
    const router = renderAt("/search?q=attention&cites=paper-9&citationType=uses_data");
    const chip = await screen.findByTestId("cites-chip");
    await waitFor(() => expect(chip).toHaveTextContent("Citing: The Cited Paper · Uses data / resource"));
    await waitFor(() => expect(lastSearchQuery(db).cites).toBe("paper-9"));
    expect(lastSearchQuery(db).citation_type).toBe("uses_data");
    // The citation type is picked from the pill.
    await userEvent.click(within(chip).getByRole("button", { name: /^Citing:/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Builds on" }));
    await waitFor(() => expect(locationSearch(router).citationType).toBe("builds_on"));
    await userEvent.click(screen.getByRole("button", { name: "Remove Citing filter" }));
    await waitFor(() => expect(locationSearch(router).cites).toBeUndefined());
    expect(locationSearch(router).citationType).toBeUndefined();
  });
});

describe("SearchPage — pagination", () => {
  it("Previous/Next page through the URL (page → offset) with the total", async () => {
    db.response = makeSearchResponse({ total: 45 });
    const router = renderAt("/search?q=attention");
    expect(await screen.findByText("45 results")).toBeInTheDocument();
    expect(screen.getByTestId("search-pagination")).toHaveTextContent("Page 1 of 3");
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

describe("SearchPage — the query field and the empty page", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("× clears the query and the URL", async () => {
    const router = renderAt("/search?q=attention&mode=fulltext");
    await screen.findByTestId("search-results");
    await userEvent.click(screen.getByRole("button", { name: "Clear the query" }));
    await waitFor(() => expect(locationSearch(router).q).toBeUndefined());
    expect(locationSearch(router).mode).toBe("fulltext");
    expect(screen.getByLabelText("Query")).toHaveValue("");
    expect(await screen.findByTestId("search-help")).toBeInTheDocument();
  });

  it("lists the recent queries that found something", async () => {
    renderAt("/search?q=attention");
    await screen.findByTestId("search-results");
    await userEvent.click(screen.getByRole("button", { name: "Clear the query" }));
    const recent = await screen.findByRole("region", { name: "Recent" });
    expect(within(recent).getByRole("link", { name: "attention" })).toHaveAttribute("href", "/search?q=attention");
  });

  it("offers ways to widen a search that found nothing", async () => {
    db.response = makeSearchResponse({ results: [], total: 0 });
    const router = renderAt("/search?q=nothing&mode=fulltext");
    const empty = await screen.findByTestId("search-empty");
    expect(empty).toHaveTextContent("No paper matches “nothing”");
    await userEvent.click(within(empty).getByRole("button", { name: "Include references" }));
    await waitFor(() => expect(locationSearch(router).scope).toBe("all"));
    expect(locationSearch(router).mode).toBe("fulltext");
  });
});
