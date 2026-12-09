/**
 * Admin labels page tests (`/admin/labels`): the pools table (create/edit/archive rows; manual
 * pools without the backfill action), the "Label existing papers" backfill dialog (estimate shown
 * before enqueueing, then the enqueued count), the edit dialog's stale warning when
 * description/guidance change, the review status card (pending labels, last run + cost; no
 * schedule form, pages are built on demand), and the admin gate for members.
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
const AUTO_POOL = makePool({ id: "pool-auto", name: "Topics", auto_label: true, label_count: 2 });
const MANUAL_POOL = makePool({
  id: "pool-manual",
  name: "My labels",
  auto_label: false,
  description: "Labels you put on papers yourself; never assigned automatically.",
  label_count: 1,
});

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
    const user = userEvent.setup();
    await user.click(within(archivedRow).getByRole("button", { name: "More actions for Organisms" }));
    const menu = await screen.findByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: /Label existing papers/ })).toHaveAttribute("aria-disabled", "true");
    expect(within(menu).getByRole("menuitem", { name: "Archive…" })).toHaveAttribute("aria-disabled", "true");
  });

  // A manual pool (`auto_label = false`, e.g. the seeded "My labels") is never labelled by the LLM
  // and the backfill refuses it with 409, so its menu has no "Label existing papers…".
  it("shows a 'manual' badge and no backfill action for a manual pool, 'active' + backfill for auto", async () => {
    installLabelsApi(
      makeDb({ pools: [AUTO_POOL, MANUAL_POOL], labels: [], backfill: { papers: 4, calls: 4, cost: 0.02 } }),
    );
    renderAt("/admin/labels");
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    const autoRow = rows.find((row) => within(row).queryByText("Topics") != null) as HTMLElement;
    const manualRow = rows.find((row) => within(row).queryByText("My labels") != null) as HTMLElement;

    const user = userEvent.setup();
    expect(within(autoRow).getByText("active")).toBeInTheDocument();
    await user.click(within(autoRow).getByRole("button", { name: "More actions for Topics" }));
    const autoMenu = await screen.findByRole("menu");
    expect(within(autoMenu).getByRole("menuitem", { name: /Label existing papers/ })).not.toHaveAttribute("aria-disabled");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());

    expect(within(manualRow).getByText("manual")).toBeInTheDocument();
    // Edit is offered; the More menu has Archive but no backfill.
    expect(within(manualRow).getByRole("button", { name: "Edit" })).toBeInTheDocument();
    await user.click(within(manualRow).getByRole("button", { name: "More actions for My labels" }));
    const manualMenu = await screen.findByRole("menu");
    expect(within(manualMenu).queryByRole("menuitem", { name: /Label existing papers/ })).toBeNull();
    expect(within(manualMenu).getByRole("menuitem", { name: "Archive…" })).toBeInTheDocument();
  });

  it("'Label existing papers' shows the estimate first, then enqueues and reports the count", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");
    const user = userEvent.setup();
    const table = await screen.findByRole("table");
    const topicsRow = within(table).getAllByRole("row").find((row) => within(row).queryByText("Topics") != null) as HTMLElement;
    await user.click(within(topicsRow).getByRole("button", { name: "More actions for Topics" }));
    await user.click(await screen.findByRole("menuitem", { name: /Label existing papers/ }));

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
    await user.click(within(topicsRow).getByRole("button", { name: "More actions for Topics" }));
    await user.click(await screen.findByRole("menuitem", { name: "Archive…" }));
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

  it("review status card: pending labels, last run with cost, and no schedule form", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderAt("/admin/labels");

    // Status card: pending labels, last run with cost; the trigger badge is shown.
    const statusCard = (await screen.findByText("Labels pending")).closest("dl") as HTMLElement;
    expect(within(statusCard).getByText("2")).toBeInTheDocument();
    expect(within(statusCard).getByText("Last run")).toBeInTheDocument();
    expect(within(statusCard).getByText("$0.31")).toBeInTheDocument();
    expect(within(statusCard).getByText("manual")).toBeInTheDocument();
    expect(within(statusCard).getByText(/built only on request/i)).toBeInTheDocument();

    // Reviews are built only on request: no hour input, no save button, no PUT /reviews/schedule call.
    expect(screen.queryByLabelText(/Hour/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save schedule" })).not.toBeInTheDocument();
    expect(screen.queryByText("Next run")).not.toBeInTheDocument();
    expect(mockApi.PUT).not.toHaveBeenCalled();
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
