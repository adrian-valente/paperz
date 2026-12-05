/**
 * Header search box tests (objective 4): the `/` keyboard shortcut focuses the box from anywhere
 * but not while typing in an input/textarea/select/contenteditable (or with a modifier), Enter
 * navigates to `/search?q=…`, and on `/search` the box shows the page's current query. Rendered
 * through the real app router (the box lives in `AppShell`), with the API mocked.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  TEST_USER,
} from "@/components/papers/test-mocks";
import {
  installSearchApi,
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

let db: SearchDb;

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [] });
  db = { response: makeSearchResponse({ results: [], total: 0 }), calls: [] };
  installSearchApi(db);
});

describe("HeaderSearchBox", () => {
  it("'/' focuses the box from anywhere on the page", async () => {
    renderAt("/library");
    await screen.findByRole("heading", { name: "Library" });
    const box = screen.getByPlaceholderText("Search papers, passages, annotations…");
    expect(box).not.toHaveFocus();
    fireEvent.keyDown(document.body, { key: "/" });
    expect(box).toHaveFocus();
  });

  it("'/' does not steal focus while typing in an input, and ignores modified '/'", async () => {
    renderAt("/library");
    await screen.findByRole("heading", { name: "Library" });
    const box = screen.getByPlaceholderText("Search papers, passages, annotations…");
    const otherInput = screen.getByLabelText("Library search");
    otherInput.focus();
    fireEvent.keyDown(otherInput, { key: "/" });
    expect(box).not.toHaveFocus();
    expect(otherInput).toHaveFocus();
    fireEvent.keyDown(document.body, { key: "/", ctrlKey: true });
    expect(box).not.toHaveFocus();
  });

  it("Enter navigates to /search?q=…", async () => {
    const router = renderAt("/library");
    await screen.findByRole("heading", { name: "Library" });
    const box = screen.getByPlaceholderText("Search papers, passages, annotations…");
    await userEvent.type(box, "graph neural networks");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/search"));
    expect(router.state.location.search).toMatchObject({ q: "graph neural networks" });
  });

  it("shows the current query when on /search", async () => {
    renderAt("/search?q=transformers&mode=fulltext");
    expect(await screen.findByLabelText("Search")).toHaveValue("transformers");
    // The page's own query box shows the same.
    expect(await screen.findByLabelText("Query")).toHaveValue("transformers");
    // …and the search ran with that query.
    await waitFor(() => expect(db.calls.at(-1)?.q).toBe("transformers"));
    expect(db.calls.at(-1)?.mode).toBe("fulltext");
  });
});
