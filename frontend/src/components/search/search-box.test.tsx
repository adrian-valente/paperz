/**
 * The global search field (G3; sprint 5: at the top of the sidebar): the `/` shortcut focuses it
 * from anywhere but not while typing in an input/textarea/select/contenteditable (or with a
 * modifier), Enter navigates to `/search?q=…`, and on `/search` the field shows the page's
 * current query. Rendered through the real app router (the field lives in the shell), with the
 * API mocked.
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

/** The sidebar's field (the pages may have their own search boxes, named otherwise). */
function findSearchField(): Promise<HTMLElement> {
  return screen.findByRole("searchbox", { name: "Search" });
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

describe("SearchBox", () => {
  it("is labelled Search, with its / hint, in the sidebar", async () => {
    renderAt("/settings");
    const field = await findSearchField();
    expect(field).toHaveAttribute("placeholder", "Search");
    expect(field).toHaveAttribute("aria-keyshortcuts", "/");
    expect(field.closest("aside")).not.toBeNull();
  });

  it("'/' focuses the field from anywhere on the page", async () => {
    renderAt("/settings");
    const field = await findSearchField();
    expect(field).not.toHaveFocus();
    fireEvent.keyDown(document.body, { key: "/" });
    expect(field).toHaveFocus();
  });

  it("'/' does not steal focus while typing in a field, and ignores modified '/'", async () => {
    renderAt("/settings");
    const field = await findSearchField();
    const other = document.createElement("input");
    document.body.append(other);
    try {
      other.focus();
      fireEvent.keyDown(other, { key: "/" });
      expect(field).not.toHaveFocus();
      expect(other).toHaveFocus();
      other.blur();
      fireEvent.keyDown(document.body, { key: "/", ctrlKey: true });
      expect(field).not.toHaveFocus();
      fireEvent.keyDown(document.body, { key: "/", metaKey: true });
      expect(field).not.toHaveFocus();
    } finally {
      other.remove();
    }
  });

  it("Enter navigates to /search?q=…", async () => {
    const router = renderAt("/settings");
    const field = await findSearchField();
    await userEvent.type(field, "graph neural networks");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/search"));
    expect(router.state.location.search).toMatchObject({ q: "graph neural networks" });
  });

  it("shows the current query when on /search", async () => {
    renderAt("/search?q=transformers&mode=fulltext");
    expect(await findSearchField()).toHaveValue("transformers");
    // …and the search ran with that query.
    await waitFor(() => expect(db.calls.at(-1)?.q).toBe("transformers"));
    expect(db.calls.at(-1)?.mode).toBe("fulltext");
  });
});
