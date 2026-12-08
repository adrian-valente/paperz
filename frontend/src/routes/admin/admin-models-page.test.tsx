/**
 * Admin models page tests (T25): the task -> model table with inline edit (PUT
 * /admin/models/{task}), and the bulk-reprocess dialog's estimate-then-confirm flow
 * (POST /admin/reprocess/estimate shows papers + cost + basis, then POST /admin/reprocess).
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import type { components } from "@/api/schema";
import {
  ADMIN_USER,
  DEFAULT_MODELS,
  EXAMPLE_ESTIMATE,
  fail,
  installDomStubs,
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

type LlmTask = components["schemas"]["LlmTask"];

interface CallOptions {
  params?: { path?: Record<string, string>; query?: Record<string, unknown> };
  body?: Record<string, unknown>;
}

function installModelsApi(models: Record<string, string>) {
  mockApi.GET.mockImplementation((path: string) => {
    if (path === "/api/v1/admin/models")
      return Promise.resolve(ok({ models: { ...models } }));
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
  mockApi.PUT.mockImplementation((path: string, options?: CallOptions) => {
    if (path === "/api/v1/admin/models/{task}") {
      const task = options?.params?.path?.task as LlmTask;
      const model = String(options?.body?.model);
      models[task] = model;
      return Promise.resolve(ok({ task, model }));
    }
    return Promise.resolve(fail(404, `no fake for PUT ${path}`));
  });
}

function installReprocessApi(estimate = EXAMPLE_ESTIMATE, enqueued = 12) {
  mockApi.POST.mockImplementation((path: string, options?: CallOptions) => {
    if (path === "/api/v1/admin/reprocess/estimate")
      return Promise.resolve(ok({ ...estimate }));
    if (path === "/api/v1/admin/reprocess")
      return Promise.resolve(ok({ enqueued, filter: options?.body?.filter }));
    return Promise.resolve(fail(404, `no fake for POST ${path}`));
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(ADMIN_USER);
});

describe("AdminModelsPage — models table", () => {
  it("lists task -> model and edits one model inline", async () => {
    const models = { ...DEFAULT_MODELS };
    installModelsApi(models);
    renderAt("/admin/models");
    const user = userEvent.setup();

    // One row per task with the current model id (scoped to the table; the card description
    // also mentions an example id).
    const table = await screen.findByRole("table");
    expect(within(table).getByText("classify_type")).toBeInTheDocument();
    expect(within(table).getByText("embed")).toBeInTheDocument();
    expect(within(table).getAllByText("mistral/mistral-large-4")).toHaveLength(5);
    expect(within(table).getByText("mistral/mistral-embed")).toBeInTheDocument();

    // Edit the classify_type model.
    const row = screen.getByText("classify_type").closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: /Edit/ }));
    const input = within(row).getByLabelText("Model for classify_type");
    await user.clear(input);
    await user.type(input, "mistral/mistral-small-2");
    await user.click(within(row).getByRole("button", { name: /Save/ }));

    await waitFor(() =>
      expect(mockApi.PUT).toHaveBeenCalledWith(
        "/api/v1/admin/models/{task}",
        expect.objectContaining({
          params: { path: { task: "classify_type" } },
          body: { model: "mistral/mistral-small-2" },
        }),
      ),
    );
    expect(models.classify_type).toBe("mistral/mistral-small-2");
    // The list refetched and shows the new model.
    await waitFor(() => expect(within(screen.getByRole("table")).getAllByText("mistral/mistral-small-2")).toHaveLength(1));
  });
});

describe("AdminModelsPage — bulk reprocess dialog", () => {
  it("fetches the estimate first, shows papers + cost + basis, then confirms", async () => {
    installModelsApi({ ...DEFAULT_MODELS });
    installReprocessApi();
    renderAt("/admin/models");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: /Bulk reprocess/ }));
    const dialog = await screen.findByRole("dialog");

    // Default filter is "stale"; ask for the estimate.
    expect(within(dialog).getByRole("combobox", { name: /Filter/ })).toHaveTextContent("Stale outputs");
    await user.click(within(dialog).getByRole("button", { name: "Estimate cost" }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/admin/reprocess/estimate", {
        body: { filter: "stale" },
      }),
    );
    // The estimate is shown before confirming: papers, cost, basis.
    expect(await within(dialog).findByText("Estimate")).toBeInTheDocument();
    expect(within(dialog).getByText("12")).toBeInTheDocument();
    expect(within(dialog).getByText("$0.84")).toBeInTheDocument();
    expect(within(dialog).getByText(/Basis:/)).toHaveTextContent(/median cost per analyzed paper/);

    // Confirm -> POST /admin/reprocess with the same filter.
    await user.click(within(dialog).getByRole("button", { name: /Reprocess 12 papers/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/admin/reprocess", {
        body: { filter: "stale" },
      }),
    );
    expect(await within(dialog).findByText("Enqueued")).toBeInTheDocument();
    expect(within(dialog).getByText(/12 papers enqueued/)).toBeInTheDocument();

    // Closed, the page keeps one line with the outcome and the way to Activity.
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText(/12 papers enqueued for reprocessing/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Follow on Activity" })).toHaveAttribute("href", "/queue");
  });

  it("re-estimates when the filter changes", async () => {
    installModelsApi({ ...DEFAULT_MODELS });
    installReprocessApi({ papers: 3, estimated_cost_usd: 0.21, basis: "3 papers x 0.07 USD (fallback constant: no analyzed papers yet)" }, 3);
    renderAt("/admin/models");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: /Bulk reprocess/ }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("combobox", { name: /Filter/ }));
    await user.click(await screen.findByRole("option", { name: "All papers with a PDF" }));
    await user.click(within(dialog).getByRole("button", { name: "Estimate cost" }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/admin/reprocess/estimate", {
        body: { filter: "all" },
      }),
    );
    expect(await within(dialog).findByText("$0.21")).toBeInTheDocument();
    expect(within(dialog).getByText("3")).toBeInTheDocument();
  });
});
