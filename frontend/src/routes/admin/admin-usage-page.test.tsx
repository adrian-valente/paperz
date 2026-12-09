/**
 * `/admin/usage` (T25) redirects to Activity's Usage view since sprint 5 S2; the view itself is
 * tested in `routes/queue/usage-view.test.tsx`.
 */
import { screen, waitFor } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import { ADMIN_USER, MEMBER_USER, fail, installDomStubs, makeUsage, mockApi, ok } from "@/components/admin/admin-test-mocks";
import { renderAt } from "@/components/admin/admin-test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/admin/admin-test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockApi.GET.mockImplementation((path: string) =>
    Promise.resolve(path === "/api/v1/admin/usage" ? ok(makeUsage()) : fail(404, `no fake for GET ${path}`)),
  );
});

describe("AdminUsagePage", () => {
  it("redirects admins to the Usage view of Activity, replacing the history entry", async () => {
    mockFetchMe.mockResolvedValue(ADMIN_USER);
    const router = renderAt("/admin/usage");
    await waitFor(() => expect(screen.getByTestId("usage-total-calls")).toHaveTextContent("1,234"), { timeout: 5000 });
    expect(router.state.location.href).toBe("/queue?view=usage");
    expect(screen.getByRole("heading", { level: 1, name: "Activity" })).toBeInTheDocument();
    expect(router.history.length).toBe(1);
  });

  it("sends members to the queue (the Usage view is for admins)", async () => {
    mockFetchMe.mockResolvedValue(MEMBER_USER);
    const router = renderAt("/admin/usage");
    expect(await screen.findByRole("heading", { level: 1, name: "Activity" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/queue");
    expect(screen.queryByRole("radiogroup", { name: "Activity view" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("usage-total-calls")).not.toBeInTheDocument();
  });
});
