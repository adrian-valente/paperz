/**
 * Settings page tests (disclosure rows with previews): API tokens (list, create with show-once
 * secret, revoke after a confirmation), admin-only invites and users, the account, the
 * appearance switch and the Administration list. The auth API module is mocked.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { ApiTokenMeta, Invite, User } from "@/api/auth-api";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { getThemeStore, THEME_STORAGE_KEY } from "@/lib/theme";
import { createAppRouter } from "@/router";

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return {
    ...actual,
    fetchMe: vi.fn(),
    listTokens: vi.fn(),
    createToken: vi.fn(),
    revokeToken: vi.fn(),
    listInvites: vi.fn(),
    createInvite: vi.fn(),
    revokeInvite: vi.fn(),
    listUsers: vi.fn(),
  };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockListTokens = vi.mocked(authApi.listTokens);
const mockCreateToken = vi.mocked(authApi.createToken);
const mockRevokeToken = vi.mocked(authApi.revokeToken);
const mockListInvites = vi.mocked(authApi.listInvites);
const mockCreateInvite = vi.mocked(authApi.createInvite);
const mockRevokeInvite = vi.mocked(authApi.revokeInvite);
const mockListUsers = vi.mocked(authApi.listUsers);

const ADMIN: User = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "ada@example.org",
  name: "Ada",
  role: "admin",
  created_at: "2026-11-26T10:00:00Z",
};

const MEMBER: User = {
  id: "22222222-2222-2222-2222-222222222222",
  email: "bob@example.org",
  name: "Bob",
  role: "member",
  created_at: "2026-11-26T11:00:00Z",
};

const TOKEN: ApiTokenMeta = {
  id: "tok-1",
  name: "browser extension",
  prefix: "pz_abc12",
  created_at: "2026-11-20T09:00:00Z",
  last_used_at: null,
};

const INVITE: Invite = {
  id: "inv-1",
  token: "inv-token-1",
  email: "carol@example.org",
  role: "member",
  expires_at: "2026-12-26T10:00:00Z",
  created_at: "2026-11-25T10:00:00Z",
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
  vi.clearAllMocks();
  // The rows remember their open state (localStorage); every test starts with them closed.
  window.localStorage.clear();
  resetDisclosureMemoryCache();
  mockFetchMe.mockResolvedValue(ADMIN);
  mockListTokens.mockResolvedValue([TOKEN]);
  mockListInvites.mockResolvedValue([INVITE]);
  mockListUsers.mockResolvedValue([ADMIN, MEMBER]);
  mockRevokeToken.mockResolvedValue(undefined);
  mockRevokeInvite.mockResolvedValue(undefined);
});

describe("SettingsPage — API tokens", () => {
  it("previews the tokens while closed, lists them and creates one, showing the secret exactly once", async () => {
    mockCreateToken.mockResolvedValue({ ...TOKEN, id: "tok-2", name: "ci bot", token: "pz_live_secret_value" });
    renderAt("/settings");
    const user = userEvent.setup();

    const row = await screen.findByRole("button", { name: "API tokens" });
    await waitFor(() => expect(row).toHaveAccessibleDescription("1 token · never used"));
    await user.click(row);
    expect(row).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText("browser extension")).toBeInTheDocument();
    expect(screen.getByText(/pz_abc12/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "New token" }));
    await user.type(await screen.findByLabelText("Name"), "ci bot");
    await user.click(screen.getByRole("button", { name: "Create token" }));

    await waitFor(() => expect(mockCreateToken).toHaveBeenCalledWith({ name: "ci bot" }));
    // The full token is shown once, right after creation.
    expect(await screen.findByDisplayValue("pz_live_secret_value")).toBeInTheDocument();
    expect(screen.getByText(/shown only once/i)).toBeInTheDocument();
  });

  it("revokes a token only after the confirmation", async () => {
    renderAt("/settings");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "API tokens" }));
    const list = await screen.findByRole("list", { name: "API tokens" });
    await user.click(within(list).getByRole("button", { name: "Revoke" }));

    const dialog = await screen.findByRole("dialog", { name: "Revoke “browser extension”?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(mockRevokeToken).not.toHaveBeenCalled();

    await user.click(within(list).getByRole("button", { name: "Revoke" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Revoke token" }));
    await waitFor(() => expect(mockRevokeToken).toHaveBeenCalledWith("tok-1"));
  });

  it("shows the empty state when there is no token", async () => {
    mockListTokens.mockResolvedValue([]);
    renderAt("/settings");
    const user = userEvent.setup();

    const row = await screen.findByRole("button", { name: "API tokens" });
    await waitFor(() => expect(row).toHaveAccessibleDescription("No tokens yet"));
    await user.click(row);
    expect(await screen.findByText(/No tokens yet\. Create one/)).toBeInTheDocument();
  });

  it("shows the Connect an agent hint: the MCP URL with a copy button, the Bearer line and the README pointer", async () => {
    renderAt("/settings");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "API tokens" }));
    const mcpUrl = `${window.location.origin}/api/v1/mcp`;
    const hint = await screen.findByRole("group", { name: "Connect an agent" });
    const urlInput = within(hint).getByLabelText("MCP server URL");
    expect(urlInput).toHaveValue(mcpUrl);
    expect(within(hint).getByText(/Authorization: Bearer/)).toBeInTheDocument();
    // the host-name note for deployments on another host, and the README pointer (no external link:
    // the public repository is published separately)
    expect(within(hint).getByText(/PAPERZ_MCP_ALLOWED_HOSTS/)).toBeInTheDocument();
    expect(
      within(hint).getByText(/Use paperz from an agent.* in the README/i),
    ).toBeInTheDocument();
    expect(within(hint).queryByRole("link")).not.toBeInTheDocument();

    await user.click(within(hint).getByRole("button", { name: "Copy" }));
    expect(await navigator.clipboard.readText()).toBe(mcpUrl);
    expect(await within(hint).findByRole("button", { name: "Copied" })).toBeInTheDocument();
  });
});

describe("SettingsPage — admin sections", () => {
  it("shows invites and users to admins and creates an invite link", async () => {
    mockCreateInvite.mockResolvedValue({ ...INVITE, id: "inv-2", token: "inv-token-2", email: "dan@example.org" });
    renderAt("/settings");
    const user = userEvent.setup();

    expect(await screen.findByRole("region", { name: /People/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Invites" }));
    expect(await screen.findByText("carol@example.org")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Email"), "dan@example.org");
    await user.click(screen.getByRole("button", { name: "Create invite" }));
    await waitFor(() => expect(mockCreateInvite).toHaveBeenCalledWith({ email: "dan@example.org", role: "member" }));
    // The full invite link is displayed once, for copying.
    expect(await screen.findByDisplayValue(/\/invite\/inv-token-2$/)).toBeInTheDocument();

    const users = screen.getByRole("button", { name: "Users" });
    expect(users).toHaveAccessibleDescription("2 people · 1 admin");
    await user.click(users);
    expect(await screen.findByText("ada@example.org")).toBeInTheDocument();
    expect(screen.getByText("bob@example.org")).toBeInTheDocument();
  });

  it("revokes an invite after the confirmation", async () => {
    renderAt("/settings");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Invites" }));
    const list = await screen.findByRole("list", { name: "Invites" });
    await user.click(within(list).getByRole("button", { name: "Revoke" }));
    const dialog = await screen.findByRole("dialog", { name: "Revoke the invite for carol@example.org?" });
    await user.click(within(dialog).getByRole("button", { name: "Revoke invite" }));
    await waitFor(() => expect(mockRevokeInvite).toHaveBeenCalledWith("inv-1"));
  });

  it("hides invites and users from members", async () => {
    mockFetchMe.mockResolvedValue(MEMBER);
    renderAt("/settings");
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "API tokens" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Invites" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Users" })).not.toBeInTheDocument();
    expect(mockListInvites).not.toHaveBeenCalled();
    expect(mockListUsers).not.toHaveBeenCalled();
  });

  it("previews the signed-in account and shows it when opened", async () => {
    renderAt("/settings");
    const user = userEvent.setup();
    const row = await screen.findByRole("button", { name: "Account" });
    await waitFor(() => expect(row).toHaveAccessibleDescription(/^Ada · admin · since /));
    await user.click(row);
    const details = (await screen.findByText("ada@example.org")).closest("dl") as HTMLElement;
    expect(within(details).getByText("Admin")).toBeInTheDocument();
    expect(within(details).getByText("Member since")).toBeInTheDocument();
  });

  it("switches the appearance from the settings, as the user menu does", async () => {
    renderAt("/settings");
    const user = userEvent.setup();
    const appearance = await screen.findByRole("radiogroup", { name: "Appearance" });
    await user.click(within(appearance).getByRole("radio", { name: "Dark" }));
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    getThemeStore().setPreference("auto");
  });
});

describe("SettingsPage — administration list", () => {
  it("lists every admin page for admins, each a link with its description", async () => {
    renderAt("/settings");
    const list = await screen.findByRole("region", { name: "Administration" });
    for (const [name, href] of [
      ["Taxonomy", "/admin/taxonomy"],
      ["Prompts", "/admin/prompts"],
      ["Models", "/admin/models"],
      ["Usage", "/queue?view=usage"],
      ["Labelling", "/admin/labels"],
    ] as const) {
      const link = within(list).getByRole("link", { name });
      expect(link).toHaveAttribute("href", href);
      expect(link).toHaveAccessibleDescription(/\w+/);
    }
    expect(within(list).getByRole("link", { name: "Models" })).toHaveAccessibleDescription(/bulk reprocess/);
    expect(within(list).getByText("admins only")).toBeInTheDocument();
  });

  it("is not shown to members", async () => {
    mockFetchMe.mockResolvedValue(MEMBER);
    renderAt("/settings");
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "API tokens" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Administration" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Usage" })).not.toBeInTheDocument();
  });
});
