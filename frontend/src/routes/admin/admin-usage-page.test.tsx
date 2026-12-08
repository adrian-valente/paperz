/**
 * Admin usage page tests (T25): totals (calls, tokens, cost), buckets table, and the
 * group-by / date-range controls driving `GET /admin/usage?group_by=&from=&to=`.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { components } from "@/api/schema";
import {
  ADMIN_USER,
  fail,
  installDomStubs,
  makeUsage,
  mockApi,
  ok,
} from "@/components/admin/admin-test-mocks";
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

type UsageResponse = components["schemas"]["UsageResponse"];

interface CallOptions {
  params?: { path?: Record<string, string>; query?: Record<string, unknown> };
}

function installUsageApi(usage: UsageResponse) {
  mockApi.GET.mockImplementation((path: string, options?: CallOptions) => {
    if (path === "/api/v1/admin/usage") {
      const query = options?.params?.query ?? {};
      return Promise.resolve(
        ok({
          ...usage,
          group_by: (query.group_by as UsageResponse["group_by"]) ?? usage.group_by,
          from: (query.from as string | null) ?? null,
          to: (query.to as string | null) ?? null,
        }),
      );
    }
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(ADMIN_USER);
});

describe("AdminUsagePage", () => {
  it("shows totals and buckets by task", async () => {
    installUsageApi(makeUsage());
    renderAt("/admin/usage");

    // Totals cards.
    expect(await screen.findByText("1,234")).toBeInTheDocument();
    expect(screen.getByText("5,600,000")).toBeInTheDocument();
    expect(screen.getByText("900,000")).toBeInTheDocument();
    expect(screen.getByText("$12.34")).toBeInTheDocument();

    // Buckets table rows by task.
    const table = await screen.findByRole("table");
    expect(within(table).getByText("classify_type")).toBeInTheDocument();
    expect(within(table).getByText("summarize")).toBeInTheDocument();
    expect(within(table).getByText("$6.50")).toBeInTheDocument();

    // The default grouping query hit the API with group_by=task.
    await waitFor(() =>
      expect(mockApi.GET).toHaveBeenCalledWith(
        "/api/v1/admin/usage",
        expect.objectContaining({
          params: expect.objectContaining({
            query: expect.objectContaining({ group_by: "task" }),
          }),
        }),
      ),
    );
  });

  it("shows the totals as numbers (calls first) and the back link to Administration", async () => {
    installUsageApi(makeUsage());
    renderAt("/admin/usage");
    await waitFor(() => expect(screen.getByTestId("usage-total-calls")).toHaveTextContent("1,234"));
    expect(screen.getByRole("link", { name: "Administration" })).toHaveAttribute("href", "/settings#administration");
  });

  it("shows an empty state instead of charts and table when no call is recorded", async () => {
    installUsageApi(
      makeUsage({ buckets: [], totals: { calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: 0 } }),
    );
    renderAt("/admin/usage");
    expect(await screen.findByText("No LLM calls yet")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByTestId("usage-total-calls")).toHaveTextContent("0");
  });

  it("switches grouping to day and sends the date range", async () => {
    installUsageApi(
      makeUsage({
        group_by: "day",
        buckets: [
          { key: "2026-11-27", calls: 100, input_tokens: 1_000_000, output_tokens: 200_000, cost_usd: 4.0 },
          { key: "2026-11-28", calls: 200, input_tokens: 2_000_000, output_tokens: 300_000, cost_usd: 5.0 },
        ],
      }),
    );
    renderAt("/admin/usage");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("radio", { name: "By day" }));
    await user.type(screen.getByLabelText("From (inclusive)"), "2026-11-01");
    await user.type(screen.getByLabelText(/^to \(exclusive\)$/i), "2026-12-01");

    await waitFor(() =>
      expect(mockApi.GET).toHaveBeenCalledWith(
        "/api/v1/admin/usage",
        expect.objectContaining({
          params: expect.objectContaining({
            query: expect.objectContaining({
              group_by: "day",
              from: "2026-11-01",
              to: "2026-12-01",
            }),
          }),
        }),
      ),
    );
    // Day buckets render in the table.
    const table = await screen.findByRole("table");
    expect(await within(table).findByText("2026-11-27")).toBeInTheDocument();
    expect(within(table).getByText("2026-11-28")).toBeInTheDocument();
  });

  it("shows 'not allowed' when the API answers 403", async () => {
    mockApi.GET.mockImplementation(() => Promise.resolve(fail(403, "admin role required")));
    renderAt("/admin/usage");
    expect(await screen.findByText("Not allowed")).toBeInTheDocument();
  });
});
