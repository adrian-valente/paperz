/**
 * R3 tests for the admin labels page's pools table (`AdminLabelsPage.tsx`): a manual pool
 * (`auto_label = false`, e.g. the seeded "My labels") is shown with a "manual" badge and without
 * the "Label existing papers…" action (the backfill refuses manual pools with 409 — the LLM
 * never labels them); auto-labelled pools keep the action.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makePool,
  makeReviewStatus,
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

const AUTO_POOL = makePool({ id: "pool-auto", name: "Topics", auto_label: true, label_count: 2 });
const MANUAL_POOL = makePool({
  id: "pool-manual",
  name: "My labels",
  auto_label: false,
  description: "Labels you put on papers yourself; never assigned automatically.",
  label_count: 1,
});

function makeDb(): LabelsDb {
  return {
    pools: [AUTO_POOL, MANUAL_POOL],
    labels: [],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: makeReviewStatus(),
    backfill: { papers: 4, calls: 4, cost: 0.02 },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

describe("AdminLabelsPage pools table — manual pools (R3)", () => {
  it("shows a 'manual' badge and no backfill action for a manual pool, 'active' + backfill for auto", async () => {
    installLabelsApi(makeDb());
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
});
