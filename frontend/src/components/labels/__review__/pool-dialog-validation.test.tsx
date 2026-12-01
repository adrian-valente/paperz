/**
 * Adversarial review tests (T35, focus (d)): `PoolDialog` max-labels validation. The input is
 * `type=number step=1`, but "2.5" survives in the field and `Number.parseInt` truncates it to 2 —
 * the dialog must reject anything that is not a whole number ≥ 1, not save the truncated value.
 */
import { fireEvent, screen, within } from "@testing-library/react";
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

const POOL = makePool({ id: "pool-0001", name: "Topics", version: 3, max_labels_per_paper: 5 });

function makeDb(): LabelsDb {
  return {
    pools: [POOL],
    labels: [],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: {
      schedule: { enabled: true, hour: 3, timezone: "Europe/Paris" },
      labels_pending: 0,
      last_run_cost_usd: null,
      next_run_at: null,
      last_run: null,
    },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

describe("PoolDialog max-labels validation (adversarial)", () => {
  it("rejects a fractional max (2.5) instead of silently saving 2", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={POOL} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    const maxInput = within(dialog).getByLabelText("Max labels per paper");
    fireEvent.change(maxInput, { target: { value: "2.5" } });
    await user.click(within(dialog).getByRole("button", { name: "Save pool" }));
    expect(await screen.findByText(/whole number of at least 1/i)).toBeInTheDocument();
    expect(mockApi.PATCH).not.toHaveBeenCalled();
  });

  it("rejects 0 and an empty max", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={POOL} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    const maxInput = within(dialog).getByLabelText("Max labels per paper");
    for (const value of ["0", ""]) {
      fireEvent.change(maxInput, { target: { value } });
      await user.click(within(dialog).getByRole("button", { name: "Save pool" }));
      expect(await screen.findByText(/whole number of at least 1/i)).toBeInTheDocument();
    }
    expect(mockApi.PATCH).not.toHaveBeenCalled();
  });

  it("saves a whole number ≥ 1 via PATCH", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<PoolDialog open onOpenChange={vi.fn()} pool={POOL} />);
    const user = userEvent.setup();
    const dialog = await screen.findByRole("dialog");
    const maxInput = within(dialog).getByLabelText("Max labels per paper");
    fireEvent.change(maxInput, { target: { value: "8" } });
    await user.click(within(dialog).getByRole("button", { name: "Save pool" }));
    const calls = mockApi.PATCH.mock.calls as [string, { params: { path: { pool_id: string } }; body: Record<string, unknown> }][];
    expect(calls).toHaveLength(1);
    expect(calls[0]?.[1].body.max_labels_per_paper).toBe(8);
  });
});
