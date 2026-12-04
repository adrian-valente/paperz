/**
 * SidebarNav tests (T25): the main links are always rendered; the admin-only "Admin" section
 * (Taxonomy, Prompts, Models, Usage) renders only for signed-in admins.
 */
import { screen, within } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import { ADMIN_USER, MEMBER_USER, installDomStubs } from "@/components/admin/admin-test-mocks";
import { renderAt } from "@/components/admin/admin-test-render";

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

function sidebarNav(): HTMLElement {
  const sidebar = document.querySelector("aside");
  if (!sidebar) throw new Error("no sidebar rendered");
  return within(sidebar).getByRole("navigation", { name: "Main" }) as unknown as HTMLElement;
}

describe("SidebarNav admin section", () => {
  it("shows the Admin section with its links to admins", async () => {
    mockFetchMe.mockResolvedValue(ADMIN_USER);
    renderAt("/library");

    const nav = await screen.findByRole("navigation", { name: "Main" });
    // Existing links are untouched.
    for (const label of ["Library", "Search", "Queue", "Needs PDF", "Graph", "Labels", "Settings"]) {
      expect(within(nav).getByRole("link", { name: label })).toBeInTheDocument();
    }
    // Admin section with links to the admin routes (appears once the session resolves).
    expect(await within(nav).findByText("Admin")).toBeInTheDocument();
    for (const [label, href] of [
      ["Taxonomy", "/admin/taxonomy"],
      ["Prompts", "/admin/prompts"],
      ["Models", "/admin/models"],
      ["Usage", "/admin/usage"],
      ["Label pools", "/admin/labels"],
    ] as const) {
      expect(within(nav).getByRole("link", { name: label })).toHaveAttribute("href", href);
    }
  });

  it("hides the Admin section from members", async () => {
    mockFetchMe.mockResolvedValue(MEMBER_USER);
    renderAt("/library");

    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Library" })).toBeInTheDocument();
    await screen.findByRole("link", { name: "Settings" });
    expect(within(nav).queryByText("Admin")).not.toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Taxonomy" })).not.toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Usage" })).not.toBeInTheDocument();
  });

  it("hides the Admin section while the session is still loading", async () => {
    mockFetchMe.mockReturnValue(new Promise(() => {}));
    renderAt("/library");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).queryByText("Admin")).not.toBeInTheDocument();
    expect(sidebarNav()).toBeInTheDocument();
  });
});
