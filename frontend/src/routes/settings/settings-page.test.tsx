/**
 * Settings page tests: API tokens (list, create with show-once secret, revoke), admin-only
 * invites and users tabs. The auth API module is mocked.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { ApiTokenMeta, Invite, User } from "@/api/auth-api";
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
  mockFetchMe.mockResolvedValue(ADMIN);
  mockListTokens.mockResolvedValue([TOKEN]);
  mockListInvites.mockResolvedValue([INVITE]);
  mockListUsers.mockResolvedValue([ADMIN, MEMBER]);
  mockRevokeToken.mockResolvedValue(undefined);
  mockRevokeInvite.mockResolvedValue(undefined);
});

describe("SettingsPage — API tokens", () => {
  it("lists tokens and creates one, showing the secret exactly once", async () => {
    mockCreateToken.mockResolvedValue({ ...TOKEN, id: "tok-2", name: "ci bot", token: "pz_live_secret_value" });
    renderAt("/settings");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("tab", { name: "API tokens" }));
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

  it("revokes a token", async () => {
    renderAt("/settings");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("tab", { name: "API tokens" }));
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(mockRevokeToken).toHaveBeenCalledWith("tok-1"));
  });
});

describe("SettingsPage — admin sections", () => {
  it("shows invites and users tabs to admins and creates an invite link", async () => {
    mockCreateInvite.mockResolvedValue({ ...INVITE, id: "inv-2", token: "inv-token-2", email: "dan@example.org" });
    renderAt("/settings");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("tab", { name: "Invites" }));
    expect(await screen.findByText("carol@example.org")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Email"), "dan@example.org");
    await user.click(screen.getByRole("button", { name: "Create invite" }));
    await waitFor(() => expect(mockCreateInvite).toHaveBeenCalledWith({ email: "dan@example.org", role: "member" }));
    // The full invite link is displayed once, for copying.
    expect(await screen.findByDisplayValue(/\/invite\/inv-token-2$/)).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Users" }));
    expect(await screen.findByText("ada@example.org")).toBeInTheDocument();
    expect(screen.getByText("bob@example.org")).toBeInTheDocument();
  });

  it("revokes an invite", async () => {
    renderAt("/settings");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Invites" }));
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(mockRevokeInvite).toHaveBeenCalledWith("inv-1"));
  });

  it("hides the admin tabs from members", async () => {
    mockFetchMe.mockResolvedValue(MEMBER);
    renderAt("/settings");
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(await screen.findByRole("tab", { name: "API tokens" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Invites" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Users" })).not.toBeInTheDocument();
    expect(mockListInvites).not.toHaveBeenCalled();
    expect(mockListUsers).not.toHaveBeenCalled();
  });

  it("shows the signed-in account on the account tab", async () => {
    renderAt("/settings");
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    // "Ada" also appears in the sidebar user menu, so assert on the account card's unique fields.
    expect((await screen.findAllByText("Ada")).length).toBeGreaterThan(0);
    expect(screen.getByText("ada@example.org")).toBeInTheDocument();
    expect(screen.getByText("admin")).toBeInTheDocument();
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
      ["Usage", "/admin/usage"],
      ["Label pools", "/admin/labels"],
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
    expect(await screen.findByRole("tab", { name: "API tokens" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Administration" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Usage" })).not.toBeInTheDocument();
  });
});
