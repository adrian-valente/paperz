/**
 * Revision history tests (design §6.8): the list shows author/trigger/model/time; "Diff" loads
 * the revision's content and shows a line-based diff against the current page (removed lines
 * struck through, additions green); "Restore" posts to `.../restore` and the page cache is
 * updated with the restored content (a new `restore` revision is written).
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  installDomStubs,
  installLabelsApi,
  makeLabel,
  makeRevision,
  makeReviewPage,
  mockApi,
  ok,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { RevisionsPanel } from "@/components/reviews/revisions-panel";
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

const CURRENT = makeReviewPage(LABEL.id, {
  content_md: "# Review\n\nCurrent line A.\nCurrent line B.",
  updated_at: "2026-12-01T10:00:00Z",
});

function makeDb(): LabelsDb {
  return {
    pools: [],
    labels: [LABEL],
    papers: [],
    paperLabels: {},
    reviewPages: { [LABEL.id]: CURRENT },
    revisions: {
      [LABEL.id]: [
        makeRevision(LABEL.id, {
          id: "rev-old",
          content_md: "# Review\n\nOld line A.\nShared line.",
          trigger: "nightly",
          author: "llm",
          created_at: "2026-12-01T09:00:00Z",
        }),
        makeRevision(LABEL.id, {
          id: "rev-new",
          content_md: CURRENT.content_md,
          trigger: "edit",
          author: "user",
          user_id: "u1",
          model: null,
          created_at: "2026-12-01T10:00:00Z",
        }),
      ],
    },
    status: { labels_pending: 0, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

describe("RevisionsPanel", () => {
  it("lists revisions newest first with author, trigger and time", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<RevisionsPanel labelId={LABEL.id} currentPage={CURRENT} />);
    const list = await screen.findByRole("list", { name: "Revisions" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    // Newest first: the user edit at 10:00, then the nightly LLM revision at 09:00.
    expect(within(rows[0] as HTMLElement).getByText("Edit")).toBeInTheDocument();
    expect(within(rows[0] as HTMLElement).getByText(/User/)).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("Nightly")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText(/LLM/)).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText(/mistral-large-4/)).toBeInTheDocument();
  });

  it("shows a line diff of a revision against the current page", async () => {
    installLabelsApi(makeDb());
    renderWithProviders(<RevisionsPanel labelId={LABEL.id} currentPage={CURRENT} />);
    const user = userEvent.setup();
    const list = await screen.findByRole("list", { name: "Revisions" });
    const rows = within(list).getAllByRole("listitem");
    // Diff the older nightly revision (second row).
    await user.click(within(rows[1] as HTMLElement).getByRole("button", { name: "Diff" }));
    const diff = await screen.findByLabelText("Diff");
    // Removed: the old line; added: the two current lines; shared line present as context.
    expect(within(diff).getByText("Old line A.")).toBeInTheDocument();
    expect(within(diff).getByText("Current line A.")).toBeInTheDocument();
    expect(within(diff).getByText("Current line B.")).toBeInTheDocument();
    expect(within(diff).getByText("Shared line.")).toBeInTheDocument();
    // The revision content was fetched from the API.
    await waitFor(() =>
      expect(mockApi.GET).toHaveBeenCalledWith("/api/v1/labels/{label_id}/review/revisions/{revision_id}", {
        params: { path: { label_id: LABEL.id, revision_id: "rev-old" } },
      }),
    );
  });

  it("restores an old revision: POST .../restore and the page cache gets the restored content", async () => {
    const db = makeDb();
    installLabelsApi(db);
    const { queryClient } = renderWithProviders(<RevisionsPanel labelId={LABEL.id} currentPage={CURRENT} />);
    const user = userEvent.setup();
    const list = await screen.findByRole("list", { name: "Revisions" });
    const rows = within(list).getAllByRole("listitem");
    await user.click(within(rows[1] as HTMLElement).getByRole("button", { name: "Restore" }));

    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith(
        "/api/v1/labels/{label_id}/review/revisions/{revision_id}/restore",
        { params: { path: { label_id: LABEL.id, revision_id: "rev-old" } } },
      ),
    );
    // The fake wrote a new `restore` revision and moved the page to the old content.
    await waitFor(() => expect(db.reviewPages[LABEL.id]?.content_md).toContain("Old line A."));
    const revisions = db.revisions[LABEL.id] ?? [];
    expect(revisions[revisions.length - 1]?.trigger).toBe("restore");
    // The hook wrote the returned page into the cache.
    await waitFor(() =>
      expect(queryClient.getQueryData<unknown>(queryKeys.reviews.page(LABEL.id))).toMatchObject({
        content_md: expect.stringContaining("Old line A."),
      }),
    );
  });
});

describe("RevisionsPanel — change summary (T48)", () => {
  it("shows the LLM build's change summary as a muted line under the revision header", async () => {
    const db = makeDb();
    const llmRevision = db.revisions[LABEL.id]![0]!;
    db.revisions[LABEL.id]![0] = {
      ...llmRevision,
      change_summary: "Integrated 3 new papers on diffusion and rewrote the intro.",
    };
    installLabelsApi(db);
    // The shared labels fake builds revision summaries without change_summary; serve it here.
    const base = mockApi.GET.getMockImplementation();
    mockApi.GET.mockImplementation((path: string, options?: unknown) => {
      if (path === "/api/v1/labels/{label_id}/review/revisions") {
        const items = [...(db.revisions[LABEL.id] ?? [])]
          .sort((a, b) => b.created_at.localeCompare(a.created_at))
          .map((r) => ({
          id: r.id,
          label_id: r.label_id,
          author: r.author,
          user_id: r.user_id,
          model: r.model,
          trigger: r.trigger,
          created_at: r.created_at,
          change_summary: r.change_summary ?? null,
          }));
        return Promise.resolve(ok({ items, next_cursor: null }));
      }
      return base?.(path, options as never);
    });
    renderWithProviders(<RevisionsPanel labelId={LABEL.id} currentPage={CURRENT} />);
    const list = await screen.findByRole("list", { name: "Revisions" });
    const rows = within(list).getAllByRole("listitem");
    // Newest first: rows[0] is the user edit (no summary), rows[1] the LLM build.
    const summary = within(rows[1] as HTMLElement).getByText(
      "Integrated 3 new papers on diffusion and rewrote the intro.",
    );
    expect(summary).toBeInTheDocument();
    expect(summary).toHaveAttribute(
      "title",
      "Integrated 3 new papers on diffusion and rewrote the intro.",
    );
    expect(within(rows[0] as HTMLElement).queryByText(/Integrated 3 new papers/)).not.toBeInTheDocument();
  });
});
