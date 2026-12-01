/**
 * Admin labels page tests (`/admin/labels`): the pools table (create/edit/archive rows), the
 * "Label existing papers" backfill dialog (estimate shown before enqueueing, then the enqueued
 * count), the edit dialog's stale warning when description/guidance change, the review schedule
 * form validation (hour must be a whole 0–23) and save, the status card (pending labels, next
 * run, last run + cost), and the admin gate for members.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  makePool,
  makeReviewStatus,
  MEMBER_USER,
  mockApi,
  TEST_USER,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderAt } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

const POOL = makePool({ id: "pool-0001", name: "Topics", label_count: 2, version: 3 });
const ARCHIVED_POOL = makePool({ id: "pool-0002", name: "Organisms", archived_at: "2026-12-01T00:00:00Z", label_count: 1 });
const LABEL = makeLabel({ id: "label-0001", pool_id: POOL.id, name: "Transformers", paper_count: 2 });

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    pools: [POOL, ARCHIVED_POOL],
    labels: [LABEL, makeLabel({ id: "label-0002", pool_id: ARCHIVED_POOL.id, name: "Yeast" })],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: makeReviewStatus(),
    backfill: { papers: 12, calls: 12, cost: 0.06 },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
    ...overrides,
  };
}

describe("AdminLabelsPage", () => {
  it("lists the pools (active and archived) with version, counts and actions", async () => {
    installLabelsApi(makeDb());
    renderAt("/admin/labels");
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Topics")).toBeInTheDocument();
    expect(within(table).getByText("v3")).toBeInTheDocument();
    expect(within(table).getByText("Organisms")).toBeInTheDocument();
    expect(within(table).getByText("archived")).toBeInTheDocument();
    expect(within(table).getAllByRole("button", { name: "Edit" })).toHaveLength(2);
    // The archived pool cannot be backfilled or archived again.
    const rows = within(table).getAllByRole("row");
    const archivedRow = rows.find((row) => within(row).queryByText("Organisms") != null) as HTMLElement;
    expect(within(archivedRow).getByRole("button", { name: /Label existing papers/ })).toBeDisabled();
    expect(within(archivedRow).getByRole("button", { name: "Archive" })).toBeDisabled();
  });

  it("'Label existing papers' shows the estimate first, then enqueues and reports the count", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");
    const user = userEvent.setup();
    const table = await screen.findByRole("table");
    const topicsRow = within(table).getAllByRole("row").find((row) => within(row).queryByText("Topics") != null) as HTMLElement;
    await user.click(within(topicsRow).getByRole("button", { name: /Label existing papers/ }));

    const dialog = await screen.findByRole("dialog");
    // Estimate fetched on open with estimate_only=true.
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/label-pools/{pool_id}/label-papers", {
        params: { path: { pool_id: POOL.id } },
        body: { estimate_only: true },
      }),
    );
    // Estimate shown: 12 papers, 12 calls, $0.06 + basis.
    const estimateAlert = (await within(dialog).findByText("Estimate")).closest('[data-slot="alert"]') as HTMLElement;
    expect(estimateAlert).toHaveTextContent("12 papers will be labelled");
    expect(estimateAlert).toHaveTextContent("12 LLM calls");
    expect(estimateAlert).toHaveTextContent("$0.06");
    expect(estimateAlert).toHaveTextContent("Basis:");
    expect(mockApi.POST).toHaveBeenCalledTimes(1);

    // Confirm -> estimate_only=false -> enqueued count shown.
    await user.click(within(dialog).getByRole("button", { name: /Label 12 papers/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/label-pools/{pool_id}/label-papers", {
        params: { path: { pool_id: POOL.id } },
        body: { estimate_only: false },
      }),
    );
    const enqueuedAlert = (await within(dialog).findByText("Enqueued")).closest('[data-slot="alert"]') as HTMLElement;
    expect(enqueuedAlert).toHaveTextContent("12 papers enqueued");
  });

  it("edit pool warns that description/guidance changes make labellings stale, and saves with PATCH", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");
    const user = userEvent.setup();
    const table = await screen.findByRole("table");
    const topicsRow = within(table).getAllByRole("row").find((row) => within(row).queryByText("Topics") != null) as HTMLElement;
    await user.click(within(topicsRow).getByRole("button", { name: "Edit" }));

    const dialog = await screen.findByRole("dialog");
    // No warning while nothing changed.
    expect(within(dialog).queryByText(/Labellings become stale/i)).not.toBeInTheDocument();
    // Change the guidance -> warning appears.
    const guidance = within(dialog).getByLabelText("Guidance for the LLM");
    await user.type(guidance, " Prefer existing labels.");
    const staleAlert = (await within(dialog).findByText(/Labellings become stale/i)).closest('[data-slot="alert"]') as HTMLElement;
    expect(staleAlert).toHaveTextContent("v3 → v4");
    await user.click(within(dialog).getByRole("button", { name: "Save pool" }));

    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/label-pools/{pool_id}", {
        params: { path: { pool_id: POOL.id } },
        body: { guidance: "Short, reusable names. Prefer existing labels.", name: undefined, description: undefined, max_labels_per_paper: undefined },
      }),
    );
    await waitFor(() => expect(db.pools.find((p) => p.id === POOL.id)?.version).toBe(4));
  });

  it("archives a pool after confirming", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");
    const user = userEvent.setup();
    const table = await screen.findByRole("table");
    const topicsRow = within(table).getAllByRole("row").find((row) => within(row).queryByText("Topics") != null) as HTMLElement;
    await user.click(within(topicsRow).getByRole("button", { name: "Archive" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/stops receiving labellings/i)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Archive pool" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/label-pools/{pool_id}/archive", {
        params: { path: { pool_id: POOL.id } },
      }),
    );
    await waitFor(() => expect(db.pools.find((p) => p.id === POOL.id)?.archived_at).not.toBeNull());
  });

  it("review schedule: rejects an invalid hour, saves a valid one with PUT /reviews/schedule, and shows status", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");
    const user = userEvent.setup();

    // Status card: pending labels, next run, last run with cost.
    const statusCard = (await screen.findByText("Labels pending")).closest("dl") as HTMLElement;
    expect(within(statusCard).getByText("2")).toBeInTheDocument();
    expect(within(statusCard).getByText("Next run")).toBeInTheDocument();
    expect(within(statusCard).getByText("Last run")).toBeInTheDocument();
    expect(within(statusCard).getByText("$0.31")).toBeInTheDocument();
    expect(within(statusCard).getAllByText(/nightly/).length).toBeGreaterThan(0);

    const hourInput = await screen.findByLabelText(/Hour/);
    // Invalid hour -> validation error + save disabled.
    await user.clear(hourInput);
    await user.type(hourInput, "25");
    expect(await screen.findByText(/whole number between 0 and 23/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save schedule" })).toBeDisabled();

    // Valid hour -> save sends the full schedule.
    await user.clear(hourInput);
    await user.type(hourInput, "5");
    await user.click(screen.getByRole("button", { name: "Save schedule" }));
    await waitFor(() =>
      expect(mockApi.PUT).toHaveBeenCalledWith("/api/v1/reviews/schedule", {
        body: { enabled: true, hour: 5, timezone: "Europe/Paris" },
      }),
    );
    await waitFor(() => expect(db.status.schedule.hour).toBe(5));
  });

  it("shows the not-allowed panel to a non-admin member", async () => {
    mockFetchMe.mockResolvedValue(MEMBER_USER);
    installLabelsApi(makeDb());
    renderAt("/admin/labels");
    expect(await screen.findByText("Not allowed")).toBeInTheDocument();
    // No pools table is rendered for members.
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
