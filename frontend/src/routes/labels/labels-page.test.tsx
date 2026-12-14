/**
 * Labels overview tests (`/labels`, slide 09): one flat list of the whole vocabulary
 * (`GET /labels?q=&sort=`), each row with name, aliases, paper count, a short description, the
 * review state in one word and the creator; the name/alias filter field; the sort by usage or
 * name; the "recently created" feed with the creating paper linked; the empty state; "New label"
 * and the link to the Labelling settings. Rendered through the real router with the mocked API.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installLabelsApi,
  makeDetail,
  makeLabel,
  makeLabeledPaper,
  makePaper,
  makeReviewPage,
  mockApi,
  TEST_USER,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderAt } from "@/components/labels/test-render";
import { resetReviewBuilds, startReviewBuild } from "@/components/reviews/review-build-store";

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
  resetReviewBuilds();
  installDomStubs();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

const PAPER = makePaper({ id: "paper-0001", citation_key: "vaswani2017attention", title: "Attention Is All You Need" });
const LABEL_TRANSFORMERS = makeLabel({
  id: "label-t",
  name: "Transformers",
  description: "Attention-based sequence models.",
  created_by: "llm",
  created_from_paper_id: PAPER.id,
  aliases: ["Attention models"],
  paper_count: 3,
  created_at: "2026-12-01T09:30:00Z",
});
const LABEL_DIFFUSION = makeLabel({
  id: "label-d",
  name: "Diffusion models",
  description: "Denoising diffusion.",
  created_by: "user",
  paper_count: 5,
  created_at: "2026-12-01T08:00:00Z",
});

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    labels: [LABEL_TRANSFORMERS, LABEL_DIFFUSION],
    papers: [makeDetail({ id: PAPER.id, title: PAPER.title, citation_key: PAPER.citation_key })],
    paperLabels: {
      [LABEL_TRANSFORMERS.id]: [makeLabeledPaper(PAPER)],
      [LABEL_DIFFUSION.id]: [],
    },
    reviewPages: {},
    revisions: {},
    status: { labels_pending: 0, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
    ...overrides,
  };
}

/** `count` more labels, so the overview's list is long. */
function manyLabels(count: number) {
  return Array.from({ length: count }, (_, index) =>
    makeLabel({
      id: `label-x${index}`,
      name: `Extra label ${index}`,
      paper_count: index,
      created_at: "2026-11-01T08:00:00Z",
    }),
  );
}

/** The overview's list (the sidebar has its own "Labels" list). */
async function overviewList(): Promise<HTMLElement> {
  return await screen.findByRole("list", { name: "All labels" });
}

/** The label row of `name` (its `li`) in the overview's list. */
async function labelRow(name: string): Promise<HTMLElement> {
  const link = await within(await overviewList()).findByRole("link", { name: new RegExp(`^${name}$`) });
  return link.closest("li") as HTMLElement;
}

describe("LabelsPage", () => {
  it("renders the whole vocabulary as one list of rows: name, aliases, count, description, review state, creator", async () => {
    installLabelsApi(
      makeDb({
        reviewPages: { [LABEL_TRANSFORMERS.id]: makeReviewPage(LABEL_TRANSFORMERS.id, { pending_papers: 2 }) },
      }),
    );
    renderAt("/labels");

    expect(await screen.findByRole("heading", { level: 1, name: "Labels" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("labels-summary")).toHaveTextContent("2 labels"));
    expect(screen.queryByRole("button", { name: /Show archived/ })).not.toBeInTheDocument();

    const transformers = await labelRow("Transformers");
    expect(within(transformers).getByRole("link", { name: /^Transformers$/ })).toHaveAttribute("href", "/labels/label-t");
    expect(transformers).toHaveTextContent("3 papers");
    expect(within(transformers).getByText("Attention models")).toBeInTheDocument();
    expect(within(transformers).getByText("Attention-based sequence models.")).toBeInTheDocument();
    expect(within(transformers).getByText("LLM")).toBeInTheDocument();
    // The review state in one quiet word, with the amber dot: papers arrived since.
    expect(await within(transformers).findByText(/^Review · /)).toBeInTheDocument();
    expect(within(transformers).getByRole("img", { name: "2 papers since the review" })).toBeInTheDocument();

    const diffusion = await labelRow("Diffusion models");
    expect(within(diffusion).getByRole("link", { name: /^Diffusion models$/ })).toHaveAttribute("href", "/labels/label-d");
    expect(within(diffusion).getByText("you")).toBeInTheDocument();
    expect(await within(diffusion).findByText("No review")).toBeInTheDocument();
    // "New label" is the one primary action; the Labelling settings are one link away.
    expect(screen.getByRole("button", { name: "New label" })).toBeEnabled();
    expect(screen.getByRole("link", { name: /Labelling settings/ })).toHaveAttribute("href", "/admin/labels");
  });

  it("shows a build in progress as Rebuilding…", async () => {
    installLabelsApi(makeDb({ reviewPages: { [LABEL_TRANSFORMERS.id]: makeReviewPage(LABEL_TRANSFORMERS.id) } }));
    startReviewBuild({
      labelId: LABEL_TRANSFORMERS.id,
      runId: "run-1",
      kind: "rebuild",
      phase: "running",
      startedAt: Date.now(),
      baseUpdatedAt: "2026-12-01T10:00:00Z",
    });
    renderAt("/labels");
    const row = await labelRow("Transformers");
    expect(await within(row).findByText("Rebuilding…")).toBeInTheDocument();
  });

  it("filters by name or alias through the API (q), and says so when nothing matches", async () => {
    installLabelsApi(makeDb({ labels: [LABEL_TRANSFORMERS, LABEL_DIFFUSION, ...manyLabels(3)] }));
    renderAt("/labels");
    const user = userEvent.setup();
    await labelRow("Transformers");

    await user.type(await screen.findByLabelText("Filter labels"), "diffusion");
    await waitFor(() =>
      expect(within(screen.getByRole("list", { name: "All labels" })).queryByRole("link", { name: /^Transformers$/ })).not.toBeInTheDocument(),
    );
    expect(await within(await overviewList()).findByRole("link", { name: /^Diffusion models$/ })).toBeInTheDocument();
    // The API was asked with q.
    expect(mockApiGet()).toHaveBeenCalledWith(
      "/api/v1/labels",
      expect.objectContaining({
        params: expect.objectContaining({ query: expect.objectContaining({ q: "diffusion" }) }),
      }),
    );
    // Aliases match too.
    await user.clear(screen.getByLabelText("Filter labels"));
    await user.type(screen.getByLabelText("Filter labels"), "attention models");
    expect(await within(await overviewList()).findByRole("link", { name: /^Transformers$/ })).toBeInTheDocument();
    // Nothing matches: say so, offer to clear.
    await user.clear(screen.getByLabelText("Filter labels"));
    await user.type(screen.getByLabelText("Filter labels"), "zzz");
    expect(await screen.findByText(/No label matches/)).toBeInTheDocument();
  });

  it("sorts by name by default and by usage (paper count) when asked", async () => {
    installLabelsApi(makeDb({ labels: [LABEL_TRANSFORMERS, LABEL_DIFFUSION, ...manyLabels(2)] }));
    renderAt("/labels");
    await labelRow("Diffusion models");
    // By name: Diffusion models before Transformers (D < T), Extras after.
    const names = await rowNames();
    expect(names.indexOf("Diffusion models")).toBeLessThan(names.indexOf("Transformers"));

    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "By usage" }));
    await waitFor(() => expect(rowNamesSync()[0]).toBe("Diffusion models")); // 5 papers, the most
    expect(mockApiGet()).toHaveBeenCalledWith(
      "/api/v1/labels",
      expect.objectContaining({
        params: expect.objectContaining({ query: expect.objectContaining({ sort: "usage" }) }),
      }),
    );
  });

  it("shows the recently created feed, with the paper that created an LLM label", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const feed = await screen.findByRole("region", { name: "Recently created labels" });
    // Newest first: Transformers (LLM, 09:30) before Diffusion (user, 08:00).
    const items = within(feed).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent(/by LLM from/);
    expect(within(items[0] as HTMLElement).getByRole("link", { name: "Transformers" })).toHaveAttribute("href", "/labels/label-t");
    const paperLink = await within(items[0] as HTMLElement).findByRole("link", { name: "Attention Is All You Need" });
    expect(paperLink).toHaveAttribute("href", "/papers/paper-0001");
    expect(items[1]).toHaveTextContent(/by you/);
  });

  it("shows the empty state when the vocabulary is empty", async () => {
    installLabelsApi(makeDb({ labels: [], paperLabels: {} }));
    renderAt("/labels");
    expect(await within(await screen.findByRole("main")).findByText("No labels yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New label" })).toBeEnabled();
  });

  it("creates a label from New label (no pool step)", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const user = userEvent.setup();
    await labelRow("Transformers");
    await user.click(screen.getByRole("button", { name: "New label" }));
    const dialog = await screen.findByRole("dialog", { name: "Create label" });
    expect(within(dialog).queryByLabelText("Pool")).not.toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("Name"), "Graph transformers");
    await user.click(within(dialog).getByRole("button", { name: "Create label" }));
    await waitFor(() =>
      expect(mockApiPost()).toHaveBeenCalledWith("/api/v1/labels", {
        body: { name: "Graph transformers", description: null },
      }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});

// --- helpers -----------------------------------------------------------------------

const mockApiGet = () => mockApi.GET;
const mockApiPost = () => mockApi.POST;

/** The visible label rows' names, in order (the list is already on screen). */
async function rowNames(): Promise<string[]> {
  return rowNamesSync(await overviewList());
}
function rowNamesSync(list: HTMLElement = screen.getByRole("list", { name: "All labels" })): string[] {
  return within(list)
    .getAllByRole("listitem")
    .map((li) => (within(li as HTMLElement).queryByRole("link")?.textContent ?? "").trim());
}
