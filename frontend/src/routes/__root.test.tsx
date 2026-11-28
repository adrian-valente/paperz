/**
 * Root-layout tests: the auth gate (anonymous → /login, or /setup while no admin exists),
 * network errors not treated as logged-out, and the app shell (nav + attribution footer).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";

import * as authApi from "@/lib/auth-api";
import type { User } from "@/lib/auth-api";
import { createAppRouter } from "@/router";

vi.mock("@/lib/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const ADMIN: User = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "ada@example.org",
  name: "Ada",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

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

beforeEach(() => {
  mockFetchMe.mockReset();
  mockFetchSetupRequired.mockReset();
});

describe("auth gate", () => {
  it("redirects anonymous users to /login", async () => {
    mockFetchMe.mockResolvedValue(null);
    mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
    const router = renderAt("/library");
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(await screen.findByRole("heading", { name: "Log in" })).toBeInTheDocument();
  });

  it("redirects anonymous users to /setup while no admin exists", async () => {
    mockFetchMe.mockResolvedValue(null);
    mockFetchSetupRequired.mockResolvedValue({ setup_required: true });
    const router = renderAt("/queue");
    await waitFor(() => expect(router.state.location.pathname).toBe("/setup"));
    expect(await screen.findByRole("heading", { name: "Create the admin account" })).toBeInTheDocument();
  });

  it("does not redirect when the session check fails with a network error", async () => {
    mockFetchMe.mockRejectedValue(new authApi.AuthApiError(0, "network error"));
    mockFetchSetupRequired.mockRejectedValue(new authApi.AuthApiError(0, "network error"));
    renderAt("/library");
    expect(await screen.findByRole("heading", { name: "Library" })).toBeInTheDocument();
  });
});

describe("app shell", () => {
  it("renders sidebar nav, user menu and the attribution footer when signed in", async () => {
    mockFetchMe.mockResolvedValue(ADMIN);
    mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
    renderAt("/library");

    expect(await screen.findByRole("heading", { name: "Library" })).toBeInTheDocument();

    const sidebar = document.querySelector("aside");
    expect(sidebar).not.toBeNull();
    const nav = within(sidebar as HTMLElement);
    for (const label of ["Library", "Queue", "Needs PDF", "Graph", "Settings"]) {
      expect(nav.getByRole("link", { name: label })).toBeInTheDocument();
    }
    // User menu shows the signed-in user once the session query resolves.
    expect(await screen.findByRole("button", { name: /Ada/ })).toBeInTheDocument();

    // Attribution footer (design §13.1–13.2).
    const footer = document.querySelector("footer");
    expect(footer).not.toBeNull();
    expect(footer?.textContent).toContain("Paper data from");
    expect(footer?.textContent).toContain("Semantic Scholar");
    expect(footer?.textContent).toContain("Thank you to arXiv for use of its open access interoperability.");
    expect(screen.getByRole("link", { name: "Semantic Scholar" })).toHaveAttribute(
      "href",
      "https://www.semanticscholar.org/",
    );
    expect(screen.getByRole("link", { name: "arXiv" })).toHaveAttribute("href", "https://arxiv.org/");
  });

  it("renders auth pages without the sidebar", async () => {
    mockFetchMe.mockResolvedValue(null);
    mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
    renderAt("/login");
    expect(await screen.findByRole("heading", { name: "Log in" })).toBeInTheDocument();
    expect(document.querySelector("aside")).toBeNull();
    expect(document.querySelector("footer")).toBeNull();
  });
});
