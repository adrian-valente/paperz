/**
 * Rebuild dialog tests (design §6.8; the build buttons are the only way a page is built).
 * Opening "Update now" / "Full rebuild" / "Write review" fetches the estimate
 * (`estimate_only=true`) and shows papers / calls / cost — plus the effective mode when it
 * differs from the requested one — in the confirm dialog before anything starts; confirming
 * posts `estimate_only=false` with the mode and shows the enqueued run id, and closing without
 * confirming never starts a build.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";

import {
  fail,
  installDomStubs,
  installLabelsApi,
  makeLabel,
  mockApi,
  ok,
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
    paperLabels: { [LABEL.id]: [] },
    reviewPages: {},
    revisions: {},
    status: { labels_pending: 1, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 7, calls: 3, cost: 0.42 },
  };
}

interface RebuildCall {
  body: { mode: string; estimate_only: boolean };
}

describe("RebuildReviewDialog", () => {
  it("fetches the estimate on open and starts an incremental build only after confirming", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<RebuildReviewButton labelId={LABEL.id} mode="incremental">Update now</RebuildReviewButton>);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Update now" }));
    const dialog = await screen.findByRole("dialog");

    // The estimate was fetched with estimate_only=true before anything is started.
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels/{label_id}/review/rebuild", {
        params: { path: { label_id: LABEL.id } },
        body: { mode: "incremental", estimate_only: true },
      }),
    );
    // The estimate is shown: 7 papers, 3 calls, $0.42.
    expect(await within(dialog).findByText("Estimate")).toBeInTheDocument();
    expect(within(dialog).getByText("7")).toBeInTheDocument();
    expect(within(dialog).getByText("3")).toBeInTheDocument();
    expect(within(dialog).getByText("$0.42")).toBeInTheDocument();
    expect(mockApi.POST).toHaveBeenCalledTimes(1);

    // Confirming starts the build (estimate_only=false) and shows the run id.
    await user.click(within(dialog).getByRole("button", { name: "Update now (incremental)" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels/{label_id}/review/rebuild", {
        params: { path: { label_id: LABEL.id } },
        body: { mode: "incremental", estimate_only: false },
      }),
    );
    expect(await within(dialog).findByText(/Build enqueued/)).toBeInTheDocument();
    expect(within(dialog).getByText(/run run-/)).toBeInTheDocument();
    const calls = mockApi.POST.mock.calls as [string, { body: RebuildCall["body"] }][];
    expect(calls.map(([, c]) => c.body)).toEqual([
      { mode: "incremental", estimate_only: true },
      { mode: "incremental", estimate_only: false },
    ]);
  });

  it("opening and closing the dialog only ever fetches the estimate (estimate_only=true)", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<RebuildReviewButton labelId={LABEL.id} mode="full">Full rebuild</RebuildReviewButton>);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Full rebuild" }));
    const dialog = await screen.findByRole("dialog");
    // The estimate arrives and is shown before anything can start.
    expect(await within(dialog).findByText("Estimate")).toBeInTheDocument();
    expect(within(dialog).getByText("$0.42")).toBeInTheDocument();

    // Close without confirming (the footer Close button; the X icon button is also named "Close").
    await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0] as HTMLElement);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    const calls = mockApi.POST.mock.calls as [string, { body: { estimate_only: boolean } }][];
    expect(calls).toHaveLength(1);
    expect(calls[0]?.[1].body.estimate_only).toBe(true);
  });

  it("full rebuild sends mode=full", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<RebuildReviewButton labelId={LABEL.id} mode="full">Full rebuild</RebuildReviewButton>);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Full rebuild" }));
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    await user.click(await within(dialog).findByRole("button", { name: "Full rebuild" }));
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(2));
    const calls = mockApi.POST.mock.calls as [string, { body: RebuildCall["body"] }][];
    expect(calls[1]?.[1].body).toEqual({ mode: "full", estimate_only: false });
  });

  it("the create-page button uses the custom title and sends mode=full", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(
      <RebuildReviewButton labelId={LABEL.id} mode="full" title="Write review">
        Write review
      </RebuildReviewButton>,
    );
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Write review" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("heading", { name: "Write review" })).toBeInTheDocument();
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels/{label_id}/review/rebuild", {
        params: { path: { label_id: LABEL.id } },
        body: { mode: "full", estimate_only: true },
      }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Write review" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels/{label_id}/review/rebuild", {
        params: { path: { label_id: LABEL.id } },
        body: { mode: "full", estimate_only: false },
      }),
    );
    expect(await within(dialog).findByText(/Build enqueued/)).toBeInTheDocument();
  });

  it("shows the effective mode in the estimate when it differs from the requested one (label doubled)", async () => {
    // The fake answers every estimate with mode=full although incremental was requested — like
    // the API does when the label's paper count doubled since its last full build.
    installLabelsApi(makeDb());
    const original = mockApi.POST.getMockImplementation();
    mockApi.POST.mockImplementation((path: string, options?: { body?: Record<string, unknown> }) => {
      if (path === "/api/v1/labels/{label_id}/review/rebuild" && options?.body?.estimate_only === true) {
        return Promise.resolve(
          ok({
            estimate_only: true,
            mode: "full",
            papers: 8,
            estimated_calls: 2,
            estimated_cost_usd: 0.9,
            basis: "8 papers, 2 calls",
            run_id: null,
          }),
        );
      }
      return original?.(path, options) ?? Promise.resolve(fail(404, "no fake"));
    });
    renderWithProviders(<RebuildReviewButton labelId={LABEL.id} mode="incremental">Update now</RebuildReviewButton>);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Update now" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/full rebuild/i)).toBeInTheDocument();
    expect(within(dialog).getByText(/doubled since its last full build/i)).toBeInTheDocument();
  });
});
