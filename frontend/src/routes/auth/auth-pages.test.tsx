/**
 * Auth-flow page tests: login (success + failure), the /login → /setup and /login → /library
 * forwards, first-user setup, and accept-invite signup. The auth API module is mocked, so no
 * network is involved.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/lib/auth-api";
import type { User } from "@/lib/auth-api";
import { createAppRouter } from "@/router";

vi.mock("@/lib/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/auth-api")>();
  return {
    ...actual,
    fetchMe: vi.fn(),
    fetchSetupRequired: vi.fn(),
    login: vi.fn(),
    setupAccount: vi.fn(),
    signup: vi.fn(),
    fetchInvite: vi.fn(),
  };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);
const mockLogin = vi.mocked(authApi.login);
const mockSetupAccount = vi.mocked(authApi.setupAccount);
const mockSignup = vi.mocked(authApi.signup);
const mockFetchInvite = vi.mocked(authApi.fetchInvite);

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
  mockFetchMe.mockResolvedValue(null);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

describe("LoginPage", () => {
  it("logs in and navigates to the library", async () => {
    mockLogin.mockResolvedValue(ADMIN);
    const router = renderAt("/login");
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Email"), "ada@example.org");
    await user.type(screen.getByLabelText("Password"), "correct horse battery");
    await user.click(screen.getByRole("button", { name: "Log in" }));

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith({ email: "ada@example.org", password: "correct horse battery" }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe("/library"));
  });

  it("shows an error and stays on /login for bad credentials (401)", async () => {
    mockLogin.mockRejectedValue(new authApi.AuthApiError(401, "Invalid credentials"));
    const router = renderAt("/login");
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Email"), "ada@example.org");
    await user.type(screen.getByLabelText("Password"), "wrong-password");
    await user.click(screen.getByRole("button", { name: "Log in" }));

    expect(await screen.findByText("Wrong email or password.")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
  });

  it("forwards to /setup while no admin exists", async () => {
    mockFetchSetupRequired.mockResolvedValue({ setup_required: true });
    const router = renderAt("/login");
    await waitFor(() => expect(router.state.location.pathname).toBe("/setup"));
  });

  it("forwards to /library when already signed in", async () => {
    mockFetchMe.mockResolvedValue(ADMIN);
    const router = renderAt("/login");
    await waitFor(() => expect(router.state.location.pathname).toBe("/library"));
  });
});

describe("SetupPage", () => {
  it("creates the first admin account and navigates to the library", async () => {
    mockFetchSetupRequired.mockResolvedValue({ setup_required: true });
    mockSetupAccount.mockResolvedValue(ADMIN);
    const router = renderAt("/setup");
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Name"), "Ada");
    await user.type(screen.getByLabelText("Email"), "ada@example.org");
    await user.type(screen.getByLabelText("Password"), "long-enough-password");
    await user.type(screen.getByLabelText("Repeat password"), "long-enough-password");
    await user.click(screen.getByRole("button", { name: "Create admin account" }));

    await waitFor(() =>
      expect(mockSetupAccount).toHaveBeenCalledWith({
        name: "Ada",
        email: "ada@example.org",
        password: "long-enough-password",
      }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe("/library"));
  });

  it("rejects mismatched passwords client-side", async () => {
    mockFetchSetupRequired.mockResolvedValue({ setup_required: true });
    renderAt("/setup");
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Name"), "Ada");
    await user.type(screen.getByLabelText("Email"), "ada@example.org");
    await user.type(screen.getByLabelText("Password"), "long-enough-password");
    await user.type(screen.getByLabelText("Repeat password"), "different-password");
    await user.click(screen.getByRole("button", { name: "Create admin account" }));

    expect(await screen.findByText("Passwords do not match.")).toBeInTheDocument();
    expect(mockSetupAccount).not.toHaveBeenCalled();
  });

  it("redirects to /login once an admin exists", async () => {
    mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
    const router = renderAt("/setup");
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
  });
});

describe("InvitePage", () => {
  const invite = {
    token: "tok-1",
    email: "bob@example.org",
    role: "member" as const,
    expires_at: "2026-12-26T10:00:00Z",
    valid: true,
  };

  it("shows the invite and signs up through it", async () => {
    mockFetchInvite.mockResolvedValue(invite);
    mockSignup.mockResolvedValue(MEMBER);
    const router = renderAt("/invite/tok-1");
    const user = userEvent.setup();

    expect(await screen.findByRole("heading", { name: "Accept invite" })).toBeInTheDocument();
    expect(await screen.findByText(/Invitation for bob@example\.org/)).toBeInTheDocument();

    await user.type(screen.getByLabelText("Name"), "Bob");
    await user.type(screen.getByLabelText("Password"), "long-enough-password");
    await user.type(screen.getByLabelText("Repeat password"), "long-enough-password");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    await waitFor(() =>
      expect(mockSignup).toHaveBeenCalledWith({
        token: "tok-1",
        name: "Bob",
        password: "long-enough-password",
      }),
    );
    expect(mockFetchInvite).toHaveBeenCalledWith("tok-1");
    await waitFor(() => expect(router.state.location.pathname).toBe("/library"));
  });

  it("shows an error and no form for an invalid or expired invite", async () => {
    mockFetchInvite.mockResolvedValue({ ...invite, valid: false });
    renderAt("/invite/tok-1");

    expect(
      await screen.findByText(/This invite link is invalid, already used, or has expired/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create account" })).not.toBeInTheDocument();
  });
});
