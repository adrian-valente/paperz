/**
 * R3 tests for the pool admin dialog (`pool-admin.tsx`): the "Labelled automatically by the LLM"
 * switch — checked = auto-labelled pool (default), unchecked = manual pool (`auto_label: false`,
 * never labelled by the LLM). Creating sends the flag; editing sends it only when changed (the
 * API does not bump the pool version for it); the stale warning is only shown while the pool
 * stays LLM-labelled (a manual pool is never backfilled).
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  installDomStubs,
  installLabelsApi,
  makePool,
  mockApi,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { PoolDialog } from "@/components/labels/pool-admin";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
});

const AUTO_POOL = makePool({ id: "pool-auto", name: "Topics", auto_label: true, version: 3 });
const MANUAL_POOL = makePool({
  id: "pool-manual",
  name: "My labels",
  auto_label: false,
  description: "Labels you put on papers yourself; never assigned automatically.",
});

function makeDb(pools = [AUTO_POOL, MANUAL_POOL]): LabelsDb {
  return {
    // Clone: the fake backend's PATCH mutates the pool objects in place.
    pools: pools.map((pool) => ({ ...pool })),
    labels: [],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: { labels_pending: 0, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

describe("PoolDialog — automatic labelling switch (R3)", () => {
  it("creates an auto-labelled pool by default (auto_label: true)", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={null} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    const toggle = within(dialog).getByLabelText("Labelled automatically by the LLM");
    expect(toggle).toBeChecked();
    await user.type(within(dialog).getByLabelText("Name"), "Topics");
    await user.click(within(dialog).getByRole("button", { name: "Create pool" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/label-pools", {
        body: expect.objectContaining({ name: "Topics", auto_label: true }),
      }),
    );
  });

  it("creates a manual pool when the switch is off (auto_label: false) and explains it", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={null} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByLabelText("Labelled automatically by the LLM"));
    // The manual-pool explanation appears.
    expect(within(dialog).getByText(/Manual pool:/)).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("Name"), "My labels");
    await user.click(within(dialog).getByRole("button", { name: "Create pool" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/label-pools", {
        body: expect.objectContaining({ name: "My labels", auto_label: false }),
      }),
    );
  });

  it("editing a manual pool shows the switch off and sends auto_label only when toggled", async () => {
    const db = makeDb();
    installLabelsApi(db);
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={MANUAL_POOL} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    const toggle = within(dialog).getByLabelText("Labelled automatically by the LLM");
    expect(toggle).not.toBeChecked();
    // Saving without touching the switch sends no auto_label field.
    await user.click(within(dialog).getByRole("button", { name: "Save pool" }));
    await waitFor(() => expect(mockApi.PATCH).toHaveBeenCalled());
    const patchCalls = mockApi.PATCH.mock.calls as [string, { body: Record<string, unknown> }][];
    expect(patchCalls[0]?.[1].body.auto_label).toBeUndefined();
    expect(db.pools.find((p) => p.id === MANUAL_POOL.id)?.auto_label).toBe(false);

    // Toggling it on sends auto_label: true (the version is not bumped by the flag itself).
    await user.click(toggle);
    await user.click(within(dialog).getByRole("button", { name: "Save pool" }));
    await waitFor(() => {
      const calls = mockApi.PATCH.mock.calls as [string, { body: Record<string, unknown> }][];
      expect(calls.some(([, c]) => c.body.auto_label === true)).toBe(true);
    });
    expect(db.pools.find((p) => p.id === MANUAL_POOL.id)?.auto_label).toBe(true);
  });

  it("hides the stale warning when the pool is manual (nothing to relabel)", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={MANUAL_POOL} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    // Change the description of the manual pool: no "labellings become stale" warning (the LLM
    // never labels it, so there is nothing to relabel).
    await user.clear(within(dialog).getByLabelText("Description"));
    await user.type(within(dialog).getByLabelText("Description"), "changed description");
    expect(within(dialog).queryByText(/Labellings become stale/)).not.toBeInTheDocument();
  });

  it("still shows the stale warning for an auto-labelled pool edit", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={AUTO_POOL} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    await user.clear(within(dialog).getByLabelText("Description"));
    await user.type(within(dialog).getByLabelText("Description"), "changed description");
    expect(await within(dialog).findByText(/Labellings become stale/)).toBeInTheDocument();
  });
});
