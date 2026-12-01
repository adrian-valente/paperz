/**
 * Review editor tests (design §6.8 "last write wins"): typing marks the draft dirty, saving
 * sends `PUT /labels/{id}/review` with `content_md` and `base_updated_at` (the version the edit
 * is based on), a clean save shows no warning, and a save whose base is older than the stored
 * page reports `overwrote_newer` and shows the overwrite warning. The preview tab renders the
 * draft as Markdown with citation links.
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
import { ReviewEditor } from "@/components/reviews/review-editor";
import { ReviewSection } from "@/components/reviews/review-section";
import { queryKeys } from "@/lib/query-keys";
import type { ReviewPageOut } from "@/components/reviews/use-reviews";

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

function makeDb(page: ReviewPageOut): LabelsDb {
  return {
    pools: [],
    labels: [LABEL],
    papers: [],
    paperLabels: { [LABEL.id]: [{ paper: PAPER, source: "llm", confidence: 0.9, rationale: null, basis: "full_text", rejected: false }] },
    reviewPages: { [LABEL.id]: page },
    revisions: { [LABEL.id]: [] },
    status: { schedule: { enabled: true, hour: 3, timezone: "Europe/Paris" }, labels_pending: 0, last_run_cost_usd: null, next_run_at: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

function renderEditor(page: ReviewPageOut) {
  return renderWithProviders(
    <ReviewEditor labelId={LABEL.id} page={page} papers={papersByCitationKey([PAPER])} />,
  );
}

describe("ReviewEditor", () => {
  it("saves with base_updated_at = the version the edit is based on; no warning on a clean save", async () => {
    const page = makeReviewPage(LABEL.id, { content_md: "# Review\n\nOld text.", updated_at: "2026-12-01T10:00:00Z" });
    const db = makeDb(page);
    installLabelsApi(db);
    renderEditor(page);
    const user = userEvent.setup();

    const saveButton = await screen.findByRole("button", { name: "Saved" });
    expect(saveButton).toBeDisabled();

    const textarea = screen.getByLabelText("Review page Markdown");
    fireEvent.change(textarea, { target: { value: "# Review\n\nNew text with [@vaswani2017attention]." } });
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const [path, options] = mockApi.PUT.mock.calls[0] as [string, { params: { path: { label_id: string } }; body: { content_md: string; base_updated_at: string } }];
    expect(path).toBe("/api/v1/labels/{label_id}/review");
    expect(options.params.path.label_id).toBe(LABEL.id);
    expect(options.body.content_md).toBe("# Review\n\nNew text with [@vaswani2017attention].");
    expect(options.body.base_updated_at).toBe("2026-12-01T10:00:00Z");
    // Clean save: no overwrite warning; the stored page now carries the new content.
    await waitFor(() => expect(db.reviewPages[LABEL.id]?.content_md).toContain("New text"));
    expect(screen.queryAllByText(/overwrote a newer version/i)).toHaveLength(0);
  });

  it("warns when the save overwrote a newer version (base_updated_at older than the stored page)", async () => {
    // The stored page was saved at 10:01 (e.g. an LLM build landed); the editor is based on 10:00.
    const storedPage = makeReviewPage(LABEL.id, { content_md: "# Review\n\nLLM text.", updated_at: "2026-12-01T10:01:00Z" });
    const db = makeDb(storedPage);
    installLabelsApi(db);
    const stalePage: ReviewPageOut = { ...storedPage, content_md: "# Review\n\nOld text.", updated_at: "2026-12-01T10:00:00Z" };
    renderEditor(stalePage);
    const user = userEvent.setup();

    const textarea = await screen.findByLabelText("Review page Markdown");
    fireEvent.change(textarea, { target: { value: "# Review\n\nOld text. Human edit." } });
    await user.click(screen.getByRole("button", { name: "Save" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/overwrote a newer version/i);
    const [, options] = mockApi.PUT.mock.calls[0] as [string, { body: { base_updated_at: string } }];
    expect(options.body.base_updated_at).toBe("2026-12-01T10:00:00Z");
    // The save still won (last write wins).
    expect(db.reviewPages[LABEL.id]?.content_md).toContain("Human edit.");
    // The warning can be dismissed.
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the draft on a refetch while editing and offers reload / keep-editing; reload follows the new page", async () => {
    const v1 = makeReviewPage(LABEL.id, { content_md: "# Review\n\nVersion one.", updated_at: "2026-12-01T10:00:00Z" });
    const db = makeDb(v1);
    installLabelsApi(db);
    const v2 = makeReviewPage(LABEL.id, { content_md: "# Review\n\nVersion two from the LLM build.", updated_at: "2026-12-01T11:00:00Z" });

    // Render through ReviewSection so the page prop comes from the query cache (like the SSE path).
    const { queryClient } = renderWithProviders(
      <ReviewSection labelId={LABEL.id} papers={papersByCitationKey([PAPER])} />,
    );
    await screen.findByText(/Version one/);
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "Edit" }));
    const textarea = await screen.findByLabelText("Review page Markdown");
    fireEvent.change(textarea, { target: { value: "# Review\n\nVersion one + my edit." } });
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();

    // Simulate the SSE `review.updated` refetch: the fake DB moved to V2.
    db.reviewPages[LABEL.id] = v2;
    await queryClient.invalidateQueries({ queryKey: queryKeys.reviews.page(LABEL.id) });
    await waitFor(() =>
      expect(queryClient.getQueryData(queryKeys.reviews.page(LABEL.id))).toMatchObject({ content_md: v2.content_md }),
    );

    // The draft survives and the notice offers the two choices.
    expect(textarea).toHaveValue("# Review\n\nVersion one + my edit.");
    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent(/changed since you started editing/i);

    // "Reload the new version" drops the edit and follows the page (clean state again).
    await user.click(screen.getByRole("button", { name: "Reload the new version" }));
    await waitFor(() => expect(textarea).toHaveValue(v2.content_md));
    expect(screen.getByRole("button", { name: "Saved" })).toBeDisabled();
    expect(mockApi.PUT).not.toHaveBeenCalled();
  });

  it("saving after a refetch while editing sends the ORIGINAL base_updated_at (never silently updated)", async () => {
    const v1 = makeReviewPage(LABEL.id, { content_md: "# Review\n\nVersion one.", updated_at: "2026-12-01T10:00:00Z" });
    const db = makeDb(v1);
    installLabelsApi(db);
    const v2 = makeReviewPage(LABEL.id, { content_md: "# Review\n\nVersion two from the LLM build.", updated_at: "2026-12-01T11:00:00Z" });
    const { queryClient } = renderWithProviders(
      <ReviewSection labelId={LABEL.id} papers={papersByCitationKey([PAPER])} />,
    );
    await screen.findByText(/Version one/);
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "Edit" }));
    const textarea = await screen.findByLabelText("Review page Markdown");
    fireEvent.change(textarea, { target: { value: "# Review\n\nVersion one + my edit." } });

    db.reviewPages[LABEL.id] = v2;
    await queryClient.invalidateQueries({ queryKey: queryKeys.reviews.page(LABEL.id) });
    await waitFor(() =>
      expect(queryClient.getQueryData(queryKeys.reviews.page(LABEL.id))).toMatchObject({ content_md: v2.content_md }),
    );
    // Keep editing (dismiss the notice) and save: the base stays the version the edit started from.
    await user.click(await screen.findByRole("button", { name: "Keep editing" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockApi.PUT).toHaveBeenCalledTimes(1));
    const [, options] = mockApi.PUT.mock.calls[0] as [
      string,
      { body: { content_md: string; base_updated_at: string } },
    ];
    expect(options.body.content_md).toBe("# Review\n\nVersion one + my edit.");
    expect(options.body.base_updated_at).toBe("2026-12-01T10:00:00Z");
    // Stored page is V2 (11:00) > base (10:00) → the server reports the overwrite.
    expect(await screen.findByRole("alert")).toHaveTextContent(/overwrote a newer version/i);
  });

  it("renders the live preview tab with citation links", async () => {
    const page = makeReviewPage(LABEL.id, { content_md: "", updated_at: "2026-12-01T10:00:00Z" });
    installLabelsApi(makeDb(page));
    renderEditor(page);
    const user = userEvent.setup();

    fireEvent.change(await screen.findByLabelText("Review page Markdown"), {
      target: { value: "Cites [@vaswani2017attention] here." },
    });
    await user.click(screen.getByRole("tab", { name: "Preview" }));
    const link = await screen.findByRole("link", { name: "@vaswani2017attention" });
    expect(link).toHaveAttribute("href", "/papers/paper-0001");
  });
});
