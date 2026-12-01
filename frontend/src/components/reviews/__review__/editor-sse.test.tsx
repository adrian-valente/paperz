/**
 * Adversarial review tests (T35, focus (b)): the editor's behavior across an SSE
 * `review.updated` refetch (the event invalidates `queryKeys.reviews.page(labelId)`, so the
 * `ReviewSection` re-renders `ReviewEditor` with a new `page` prop).
 *
 * - While the user is editing, the textarea must NOT be wiped; the save then sends the old
 *   `base_updated_at` and the server's `overwrote_newer` warning shows. (regression test)
 * - When the user has NO unsaved edits, the editor must follow the new page: the textarea shows
 *   the new content, the Save button stays disabled, and nothing is ever PUT. A phantom
 *   "unsaved changes" state here would let one click clobber the fresh LLM build with the stale
 *   draft.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  makePaper,
  makeReviewPage,
  mockApi,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { papersByCitationKey } from "@/components/reviews/citations";
import { ReviewSection } from "@/components/reviews/review-section";
import { queryKeys } from "@/lib/query-keys";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeEach(() => {
  vi.clearAllMocks();
  installDomStubs();
});

const LABEL = makeLabel({ id: "label-0001", pool_id: "pool-0001" });
const PAPER = makePaper({ id: "paper-0001", citation_key: "vaswani2017attention" });

const V1 = makeReviewPage(LABEL.id, {
  content_md: "# Review\n\nVersion one.",
  updated_at: "2026-12-01T10:00:00Z",
});
const V2 = makeReviewPage(LABEL.id, {
  content_md: "# Review\n\nVersion two from the LLM build.",
  updated_at: "2026-12-01T11:00:00Z",
});

function makeDb(): LabelsDb {
  return {
    pools: [],
    labels: [LABEL],
    papers: [],
    paperLabels: { [LABEL.id]: [] },
    reviewPages: { [LABEL.id]: V1 },
    revisions: { [LABEL.id]: [] },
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

async function openEditor() {
  const { queryClient } = renderWithProviders(
    <ReviewSection labelId={LABEL.id} papers={papersByCitationKey([PAPER])} />,
  );
  await screen.findByText(/Version one/); // View tab shows the page
  const user = userEvent.setup();
  await user.click(screen.getByRole("tab", { name: "Edit" }));
  const textarea = await screen.findByLabelText("Review page Markdown");
  return { queryClient, user, textarea };
}

/** Simulate the SSE `review.updated` invalidation: the fake DB moved to V2, refetch the page. */
async function sseReviewUpdated(db: LabelsDb, queryClient: ReturnType<typeof renderWithProviders>["queryClient"]) {
  db.reviewPages[LABEL.id] = V2;
  await queryClient.invalidateQueries({ queryKey: queryKeys.reviews.page(LABEL.id) });
  await waitFor(() =>
    expect(queryClient.getQueryData(queryKeys.reviews.page(LABEL.id))).toMatchObject({
      content_md: V2.content_md,
    }),
  );
}

describe("ReviewEditor across an SSE review.updated refetch", () => {
  it("follows the new page when the user has no unsaved edits (no phantom dirty state, nothing to save)", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const { queryClient, textarea } = await openEditor();
    expect(textarea).toHaveValue(V1.content_md);
    expect(screen.getByRole("button", { name: "Saved" })).toBeDisabled();

    await sseReviewUpdated(db, queryClient);

    // The editor must show the new content and stay clean.
    await waitFor(() => expect(textarea).toHaveValue(V2.content_md));
    expect(screen.getByRole("button", { name: "Saved" })).toBeDisabled();
    expect(screen.queryByText(/Unsaved changes/)).not.toBeInTheDocument();
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("does not wipe the textarea while editing; the save sends the old base and warns overwrote_newer", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const { queryClient, user, textarea } = await openEditor();
    fireEvent.change(textarea, { target: { value: "# Review\n\nVersion one + my edit." } });
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();

    await sseReviewUpdated(db, queryClient);

    // The in-progress edit survives the refetch.
    expect(textarea).toHaveValue("# Review\n\nVersion one + my edit.");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const [, options] = mockApi.PUT.mock.calls[0] as [
      string,
      { params: { path: { label_id: string } }; body: { content_md: string; base_updated_at: string } },
    ];
    expect(options.params.path.label_id).toBe(LABEL.id);
    expect(options.body.content_md).toBe("# Review\n\nVersion one + my edit.");
    // The base is still the version the edit started from (10:00), not the refetched 11:00.
    expect(options.body.base_updated_at).toBe("2026-12-01T10:00:00Z");
    // Stored page is 11:00 > base 10:00 → the server reports the overwrite.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/overwrote a newer version/i);
  });
});
