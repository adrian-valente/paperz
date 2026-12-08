/**
 * Adversarial review test (T35, focus (d)): estimate dialogs must never start work without an
 * explicit confirm. Opening the rebuild dialog only fetches `estimate_only=true`; closing it
 * (or leaving it open) without clicking the confirm button must never send `estimate_only=false`.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";

import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  mockApi,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { RebuildReviewDialog, type RebuildDialogOptions } from "@/components/reviews/rebuild-dialog";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

/** The dialog behind a button, as the label header opens it. */
function RebuildReviewButton({ children, ...options }: RebuildDialogOptions & { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        {children}
      </button>
      <RebuildReviewDialog {...options} open={open} onOpenChange={setOpen} />
    </>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
});

const LABEL = makeLabel({ id: "label-0001", pool_id: "pool-0001" });

function makeDb(): LabelsDb {
  return {
    pools: [],
    labels: [LABEL],
    papers: [],
    paperLabels: {},
    reviewPages: {},
    revisions: {},
    status: {
      labels_pending: 1,
      last_run_cost_usd: null,
      last_run: null,
    },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 4, calls: 2, cost: 0.1 },
  };
}

describe("RebuildReviewDialog never starts work without confirmation", () => {
  it("opening and closing the dialog only ever fetches the estimate (estimate_only=true)", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<RebuildReviewButton labelId={LABEL.id} mode="full">Full rebuild</RebuildReviewButton>);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Full rebuild" }));
    const dialog = await screen.findByRole("dialog");
    // The estimate arrives and is shown before anything can start.
    expect(await within(dialog).findByText("Estimate")).toBeInTheDocument();
    expect(within(dialog).getByText("$0.10")).toBeInTheDocument();

    // Close without confirming (the footer Close button; the X icon button is also named "Close").
    await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0] as HTMLElement);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    const calls = mockApi.POST.mock.calls as [string, { body: { estimate_only: boolean } }][];
    expect(calls).toHaveLength(1);
    expect(calls[0]?.[1].body.estimate_only).toBe(true);
  });
});
