/**
 * Label page tests (`/labels/$labelId`, sprint 5 A7, slide 09): the header (pool, creator, serif
 * title, aliases, the quiet meta line), the build action that follows the review (Write review,
 * Rebuild review, Update now · N pending, nothing when up to date) and the More menu with every
 * other tool; the review as an article (author–year citations, unknown keys as plain text, the
 * contents of a long review); the editor in place; the papers and the revision history one
 * disclosure row away; the live status line of a build; the not-found state.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { publishLiveEvent } from "@/components/layout/live-events";
import { LabelHeader } from "@/components/labels/label-header";
import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  makeLabeledPaper,
  makePaper,
  makePool,
  makeReviewPage,
  makeRevision,
  mockApi,
  TEST_USER,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderAt, renderWithProviders } from "@/components/labels/test-render";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { resetReviewBuilds, startReviewBuild } from "@/components/reviews/review-build-store";
import { queryKeys } from "@/lib/query-keys";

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
  window.localStorage.clear();
  window.sessionStorage.clear();
  resetDisclosureMemoryCache();
  resetReviewBuilds();
  installDomStubs();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

const POOL = makePool({ id: "pool-0001", name: "Topics" });
const LABEL = makeLabel({
  id: "label-0001",
  pool_id: POOL.id,
  name: "Transformers",
  created_by: "llm",
  aliases: ["Attention models"],
  paper_count: 2,
});
const PAPER_A = makePaper({ id: "paper-a", citation_key: "vaswani2017attention", title: "Attention Is All You Need", year: 2017 });
const PAPER_B = makePaper({
  id: "paper-b",
  citation_key: "he2016resnet",
  title: "Deep Residual Learning",
  authors: [{ id: "a-he", name: "Kaiming He" }],
  year: 2016,
  primary_type: { key: "method", name: "Method / tool / algorithm" },
});

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    pools: [POOL],
    labels: [LABEL],
    papers: [],
    paperLabels: {
      [LABEL.id]: [
        makeLabeledPaper(PAPER_A, { source: "llm", confidence: 0.92, basis: "abstract" }),
        makeLabeledPaper(PAPER_B, { source: "llm", confidence: 0.7, basis: "full_text" }),
        makeLabeledPaper(PAPER_B, { source: "human", confidence: null, basis: null, rejected: true, rationale: "Removed by a user" }),
      ],
    },
    reviewPages: {
      [LABEL.id]: makeReviewPage(LABEL.id, {
        content_md:
          "## Transformers\n\nAttention changed NLP [@vaswani2017attention]; see also [@he2016resnet] and [@invented2024key].",
        pending_papers: 2,
        needs_full_rebuild: false,
        updated_by: "llm",
        updated_by_model: "mistral-large-4",
      }),
    },
    revisions: {
      [LABEL.id]: [makeRevision(LABEL.id, { id: "rev-1", trigger: "manual" })],
    },
    status: { labels_pending: 1, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 2, calls: 1, cost: 0.05 },
    ...overrides,
  };
}

async function openMore(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "More actions" }));
  return screen.findByRole("menu");
}

describe("LabelPage", () => {
  it("renders the header: pool, creator, serif title, aliases, the quiet meta line", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);

    expect(await screen.findByRole("heading", { level: 1, name: "Transformers" })).toBeInTheDocument();
    const main = screen.getByRole("main");
    expect(await within(main).findByRole("link", { name: "Topics" })).toHaveAttribute("href", "/labels");
    expect(within(main).getByText(/created by LLM on/)).toBeInTheDocument();
    expect(within(main).getByText("Also called Attention models")).toBeInTheDocument();
    const meta = await screen.findByTestId("label-meta");
    await waitFor(() => expect(meta).toHaveTextContent(/2 papers · review updated .* · mistral-large-4/));
    expect(within(main).getByRole("link", { name: "All labels" })).toHaveAttribute("href", "/labels");
  });

  it("renders the review as an article with author–year citations; unknown keys stay plain text", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);

    const article = await screen.findByRole("article", { name: "Review" });
    expect(await within(article).findByRole("heading", { level: 2, name: "Transformers" })).toBeInTheDocument();
    const link = await within(article).findByRole("link", { name: "Vaswani, 2017" });
    expect(link).toHaveAttribute("href", "/papers/paper-a");
    expect(within(article).getByRole("link", { name: "He, 2016" })).toHaveAttribute("href", "/papers/paper-b");
    // The invented key is read as plain text, never a link.
    expect(within(article).getByText("Invented, 2024")).toBeInTheDocument();
    expect(within(article).queryByRole("link", { name: /Invented/ })).not.toBeInTheDocument();
  });

  it("offers Update now · N pending as the build action and every other tool in More", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    expect(await screen.findByRole("button", { name: "Update now · 2 pending" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write review" })).not.toBeInTheDocument();

    const menu = await openMore(user);
    for (const name of ["Update now…", "Full rebuild…", "Edit review", "Revision history", "Rename / describe…", "Merge into…", "Show in the library"]) {
      expect(within(menu).getByRole("menuitem", { name: new RegExp(`^${name}`) })).toBeInTheDocument();
    }
    // A full rebuild shows its estimate first and starts only on confirm.
    await user.click(within(menu).getByRole("menuitem", { name: "Full rebuild…" }));
    const dialog = await screen.findByRole("dialog", { name: "Full rebuild" });
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/labels/{label_id}/review/rebuild", {
        params: { path: { label_id: LABEL.id } },
        body: { mode: "full", estimate_only: true },
      }),
    );
    expect(await within(dialog).findByText("$0.05")).toBeInTheDocument();
    expect(mockApi.POST).toHaveBeenCalledTimes(1);
  });

  it("offers Rebuild review when the label needs a full rebuild", async () => {
    const db = makeDb();
    db.reviewPages[LABEL.id] = { ...db.reviewPages[LABEL.id]!, needs_full_rebuild: true };
    installLabelsApi(db);
    renderAt(`/labels/${LABEL.id}`);
    const button = await screen.findByRole("button", { name: /Rebuild review/ });
    expect(within(button).getByRole("img", { name: /changed a lot/ })).toBeInTheDocument();
  });

  it("says Up to date when nothing is pending", async () => {
    const db = makeDb();
    db.reviewPages[LABEL.id] = { ...db.reviewPages[LABEL.id]!, pending_papers: 0 };
    installLabelsApi(db);
    renderAt(`/labels/${LABEL.id}`);
    expect(await screen.findByText("Up to date")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Update now/ })).not.toBeInTheDocument();
  });

  it("without a review: Write review is the primary action (R2: reviews only on request)", async () => {
    installLabelsApi(makeDb({ reviewPages: {} }));
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    expect(await screen.findByRole("heading", { name: "No review yet" })).toBeInTheDocument();
    expect(screen.getByText(/only written when you ask/i)).toBeInTheDocument();
    const write = screen.getByRole("button", { name: "Write review" });
    expect(screen.queryByRole("button", { name: /Update now/ })).not.toBeInTheDocument();
    await user.click(write);
    const dialog = await screen.findByRole("dialog", { name: "Write review" });
    await user.click(await within(dialog).findByRole("button", { name: "Write review" }));
    expect(await within(dialog).findByText("Build enqueued")).toBeInTheDocument();
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenLastCalledWith("/api/v1/labels/{label_id}/review/rebuild", {
        params: { path: { label_id: LABEL.id } },
        body: { mode: "full", estimate_only: false },
      }),
    );
    // The first build in progress: the status line under the action row, the article's shape.
    const closeButtons = within(dialog).getAllByRole("button", { name: "Close" });
    await user.click(closeButtons[closeButtons.length - 1] as HTMLElement);
    expect(await screen.findByText(/Writing the review/)).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Writing the review" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write review" })).not.toBeInTheDocument();
  });

  it("disables Write review for a label without papers and says why", async () => {
    const empty = { ...LABEL, paper_count: 0 };
    installLabelsApi(makeDb({ labels: [empty], paperLabels: { [LABEL.id]: [] }, reviewPages: {} }));
    renderAt(`/labels/${LABEL.id}`);
    expect(await screen.findByRole("button", { name: "Write review" })).toBeDisabled();
    expect(screen.getByText(/No paper carries this label yet, so there is nothing to review/)).toBeInTheDocument();
  });

  it("opens the papers one disclosure row away, saying how each paper carries the label", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    const row = await screen.findByRole("button", { name: "Papers" });
    await user.click(row);
    const list = await screen.findByRole("list", { name: "Papers labelled Transformers" });
    const items = within(list).getAllByRole("listitem");
    // Kept papers first, oldest first... the removed one last.
    expect(items[0]).toHaveTextContent(/Attention Is All You Need/);
    expect(items[0]).toHaveTextContent(/LLM · 92%/);
    expect(items[0]).toHaveTextContent(/from abstract/);
    expect(items[1]).toHaveTextContent(/Deep Residual Learning/);
    expect(items[1]).toHaveTextContent(/removed by you/);
    expect(items[1]).toHaveTextContent(/LLM suggested · 70%/);
    expect(within(list).getByRole("link", { name: "Attention Is All You Need" })).toHaveAttribute("href", "/papers/paper-a");
  });

  it("opens the editor in place of the article from More, and Done brings the article back", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    await screen.findByRole("link", { name: "Vaswani, 2017" });
    const menu = await openMore(user);
    await user.click(within(menu).getByRole("menuitem", { name: "Edit review" }));
    const textarea = (await screen.findByLabelText("Review page Markdown")) as HTMLTextAreaElement;
    expect(textarea.value).toContain("Attention changed NLP");
    await waitFor(() => expect(textarea).toHaveFocus());
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByRole("link", { name: "Vaswani, 2017" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Review page Markdown")).not.toBeInTheDocument();
  });

  it("asks before discarding unsaved edits", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    await screen.findByRole("link", { name: "Vaswani, 2017" });
    await user.click(within(await openMore(user)).getByRole("menuitem", { name: "Edit review" }));
    await user.type(await screen.findByLabelText("Review page Markdown"), " More.");
    await user.click(screen.getByRole("button", { name: "Done" }));
    const confirm = await screen.findByRole("dialog", { name: "Discard unsaved changes?" });
    await user.click(within(confirm).getByRole("button", { name: "Keep editing" }));
    expect((screen.getByLabelText("Review page Markdown") as HTMLTextAreaElement).value).toContain("More.");
  });

  it("opens the revision history row from More", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    const historyRow = await screen.findByRole("button", { name: "Revision history" });
    expect(historyRow).toHaveAttribute("aria-expanded", "false");
    await user.click(within(await openMore(user)).getByRole("menuitem", { name: "Revision history" }));
    await waitFor(() => expect(historyRow).toHaveAttribute("aria-expanded", "true"));
    const revisions = await screen.findByRole("list", { name: "Revisions" });
    expect(within(revisions).getByText("Manual")).toBeInTheDocument();
  });

  it("renames the label from More", async () => {
    installLabelsApi(makeDb());
    renderAt(`/labels/${LABEL.id}`);
    const user = userEvent.setup();
    await user.click(within(await openMore(user)).getByRole("menuitem", { name: "Rename / describe…" }));
    const dialog = await screen.findByRole("dialog");
    const nameInput = within(dialog).getByLabelText("Name");
    await user.clear(nameInput);
    await user.type(nameInput, "Self-attention");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/labels/{label_id}", {
        params: { path: { label_id: LABEL.id } },
        body: { name: "Self-attention", description: undefined },
      }),
    );
  });

  it("shows 'not found' for an unknown label id", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels/does-not-exist");
    expect(await screen.findByRole("heading", { name: "Label not found" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to labels" })).toHaveAttribute("href", "/labels");
  });
});

describe("LabelHeader — a build followed live", () => {
  it("steps through queued → writing → saving with the stream, and ends when the new revision lands", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const page = db.reviewPages[LABEL.id]!;
    startReviewBuild({
      labelId: LABEL.id,
      runId: "run-7",
      kind: "update",
      phase: "queued",
      startedAt: Date.now(),
      baseUpdatedAt: page.updated_at,
    });
    const { queryClient } = renderWithProviders(
      <LabelHeader label={LABEL} pool={POOL} mergedInto={null} onEditReview={() => {}} onShowHistory={() => {}} />,
    );
    const line = await screen.findByTestId("review-status-line");
    await waitFor(() => expect(line).toHaveTextContent("Updating the review · queued, step 1 of 3"));
    // While it builds, no second build can be started from the action row.
    expect(screen.queryByRole("button", { name: /Update now/ })).not.toBeInTheDocument();

    act(() => publishLiveEvent({ type: "review.build", run_id: "run-7", label_id: null, state: "running" }));
    expect(line).toHaveTextContent("Updating the review · writing, step 2 of 3");
    act(() => publishLiveEvent({ type: "review.build", run_id: "run-7", label_id: LABEL.id, state: "done" }));
    expect(line).toHaveTextContent("saving, step 3 of 3");

    // The new revision lands (the stream's review.updated refetches the page): the line empties.
    db.reviewPages[LABEL.id] = { ...page, updated_at: "2026-12-02T10:00:00Z", pending_papers: 0 };
    await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.reviews.page(LABEL.id) }));
    await waitFor(() => expect(screen.getByTestId("review-status-line")).toBeEmptyDOMElement());
    expect(window.sessionStorage.getItem("paperz.review-builds.v1")).toBe("{}");
  });

  it("shows a failed build with its error and Retry, which asks for confirmation again", async () => {
    const db = makeDb({
      status: {
        labels_pending: 1,
        last_run_cost_usd: 0.01,
        last_run: {
          id: "run-9",
          trigger: "manual",
          started_at: "2026-12-02T10:00:00Z",
          finished_at: "2026-12-02T10:01:00Z",
          labels_built: 0,
          labels_failed: 1,
          cost_usd: 0.01,
          error: "LlmError: quota exceeded",
        },
      },
    });
    installLabelsApi(db);
    startReviewBuild({
      labelId: LABEL.id,
      runId: "run-9",
      kind: "rebuild",
      phase: "running",
      startedAt: Date.now(),
      baseUpdatedAt: db.reviewPages[LABEL.id]!.updated_at,
    });
    renderWithProviders(
      <LabelHeader label={LABEL} pool={POOL} mergedInto={null} onEditReview={() => {}} onShowHistory={() => {}} />,
    );
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByTestId("review-status-line")).toHaveTextContent(/Rebuilding the review/));
    act(() => publishLiveEvent({ type: "review.build", run_id: "run-9", label_id: LABEL.id, state: "failed" }));
    const alert = await screen.findByRole("alert");
    await waitFor(() => expect(alert).toHaveTextContent("The review build failed: LlmError: quota exceeded"));
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("dialog", { name: "Full rebuild" })).toBeInTheDocument();
  });
});
