/**
 * Labels overview tests (`/labels`, sprint 5 slide 09): pools as disclosure groups of label rows
 * (name, aliases, paper count, the review state in one word, creator); the filter (above 20
 * labels); "Show archived" (archived pools, merged labels); the "recently created" feed with the
 * creating paper linked; the empty state when there are no pools yet (with the admin link for
 * admins). Rendered through the real router with the mocked API.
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
  makePool,
  makeReviewPage,
  TEST_USER,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderAt } from "@/components/labels/test-render";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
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
  resetDisclosureMemoryCache();
  resetReviewBuilds();
  installDomStubs();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

const POOL = makePool({ id: "pool-0001", name: "Topics", label_count: 2 });
const PAPER = makePaper({ id: "paper-0001", citation_key: "vaswani2017attention", title: "Attention Is All You Need" });
const LABEL_TRANSFORMERS = makeLabel({
  id: "label-t",
  pool_id: POOL.id,
  name: "Transformers",
  created_by: "llm",
  created_from_paper_id: PAPER.id,
  aliases: ["Attention models"],
  paper_count: 3,
  created_at: "2026-12-01T09:30:00Z",
});
const LABEL_DIFFUSION = makeLabel({
  id: "label-d",
  pool_id: POOL.id,
  name: "Diffusion models",
  created_by: "user",
  paper_count: 5,
  created_at: "2026-12-01T08:00:00Z",
});

function makeDb(overrides: Partial<LabelsDb> = {}): LabelsDb {
  return {
    pools: [POOL],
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

/** `count` more labels in the pool, so the overview offers its filter (above 20 labels). */
function manyLabels(count: number) {
  return Array.from({ length: count }, (_, index) =>
    makeLabel({ id: `label-x${index}`, pool_id: POOL.id, name: `Extra label ${index}`, created_at: "2026-11-01T08:00:00Z" }),
  );
}

describe("LabelsPage", () => {
  it("renders each pool as a group of label rows: name, aliases, count, review state, creator", async () => {
    installLabelsApi(
      makeDb({
        reviewPages: { [LABEL_TRANSFORMERS.id]: makeReviewPage(LABEL_TRANSFORMERS.id, { pending_papers: 2 }) },
      }),
    );
    renderAt("/labels");

    expect(await screen.findByRole("heading", { level: 1, name: "Labels" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("labels-summary")).toHaveTextContent("2 in 1 pool"));
    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    expect(within(poolSection).getByRole("heading", { name: "Topics" })).toBeInTheDocument();
    const transformers = await within(poolSection).findByRole("link", { name: "Transformers" });
    expect(transformers).toHaveAttribute("href", "/labels/label-t");
    const row = transformers.closest("li") as HTMLElement;
    expect(row).toHaveTextContent("3 papers");
    expect(within(row).getByText("Attention models")).toBeInTheDocument();
    expect(within(row).getByText("LLM")).toBeInTheDocument();
    // The review state in one quiet word, with the amber dot: papers arrived since.
    expect(await within(row).findByText(/^Review · /)).toBeInTheDocument();
    expect(within(row).getByRole("img", { name: "2 papers since the review" })).toBeInTheDocument();
    const diffusion = within(poolSection).getByRole("link", { name: "Diffusion models" });
    expect(diffusion).toHaveAttribute("href", "/labels/label-d");
    const diffusionRow = diffusion.closest("li") as HTMLElement;
    expect(within(diffusionRow).getByText("you")).toBeInTheDocument();
    expect(await within(diffusionRow).findByText("No review")).toBeInTheDocument();
    // "New label" is the one primary action.
    expect(screen.getByRole("button", { name: "New label" })).toBeEnabled();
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
    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    const row = (await within(poolSection).findByRole("link", { name: "Transformers" })).closest("li") as HTMLElement;
    expect(await within(row).findByText("Rebuilding…")).toBeInTheDocument();
  });

  it("collapses a pool and remembers it", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const user = userEvent.setup();
    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    const toggle = within(poolSection).getByRole("button", { name: "Topics" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await within(poolSection).findByRole("link", { name: "Transformers" });
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(poolSection).queryByRole("link", { name: "Diffusion models" })).not.toBeInTheDocument();
    expect(window.localStorage.getItem("paperz.disclosure.v1")).toContain("pool-0001");
  });

  it("offers the filter above 20 labels; it matches names, aliases and descriptions", async () => {
    const extra = manyLabels(19);
    installLabelsApi(makeDb({ pools: [{ ...POOL, label_count: 21 }], labels: [LABEL_TRANSFORMERS, LABEL_DIFFUSION, ...extra] }));
    renderAt("/labels");
    const user = userEvent.setup();
    const poolSection = await screen.findByRole("region", { name: "Pool Topics" });
    await within(poolSection).findByRole("link", { name: "Transformers" });

    await user.type(await screen.findByLabelText("Filter labels"), "diffusion");
    await waitFor(() =>
      expect(within(poolSection).queryByRole("link", { name: "Transformers" })).not.toBeInTheDocument(),
    );
    expect(within(poolSection).getByRole("link", { name: "Diffusion models" })).toBeInTheDocument();
    // Aliases match too.
    await user.clear(screen.getByLabelText("Filter labels"));
    await user.type(screen.getByLabelText("Filter labels"), "attention models");
    expect(await within(poolSection).findByRole("link", { name: "Transformers" })).toBeInTheDocument();
    // Nothing matches: say so, offer to clear.
    await user.clear(screen.getByLabelText("Filter labels"));
    await user.type(screen.getByLabelText("Filter labels"), "zzz");
    expect(await screen.findByText(/No label matches/)).toBeInTheDocument();
  });

  it("has no filter field with few labels", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    await screen.findByRole("link", { name: "Transformers" });
    expect(screen.queryByLabelText("Filter labels")).not.toBeInTheDocument();
  });

  it("Show archived adds archived pools and merged labels", async () => {
    const archivedPool = makePool({ id: "pool-old", name: "Old topics", archived_at: "2026-11-30T09:00:00Z", label_count: 1 });
    const oldLabel = makeLabel({ id: "label-old", pool_id: archivedPool.id, name: "Old label" });
    const merged = makeLabel({ id: "label-m", pool_id: POOL.id, name: "Attention", merged_into: LABEL_TRANSFORMERS.id });
    installLabelsApi(makeDb({ pools: [POOL, archivedPool], labels: [LABEL_TRANSFORMERS, LABEL_DIFFUSION, merged, oldLabel] }));
    renderAt("/labels");
    const user = userEvent.setup();
    const topicsBefore = await screen.findByRole("region", { name: "Pool Topics" });
    await within(topicsBefore).findByRole("link", { name: "Transformers" });
    expect(screen.queryByRole("region", { name: "Pool Old topics" })).not.toBeInTheDocument();
    expect(within(topicsBefore).queryByRole("link", { name: "Attention" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Show archived" }));
    const archived = await screen.findByRole("region", { name: "Pool Old topics" });
    expect(within(archived).getByText("archived")).toBeInTheDocument();
    expect(await within(archived).findByRole("link", { name: "Old label" })).toBeInTheDocument();
    const topics = screen.getByRole("region", { name: "Pool Topics" });
    const mergedRow = (await within(topics).findByRole("link", { name: "Attention" })).closest("li") as HTMLElement;
    expect(mergedRow).toHaveTextContent("Merged into Transformers");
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

  it("shows the empty state (with the admin link for admins) when there are no pools", async () => {
    installLabelsApi(makeDb({ pools: [], labels: [], paperLabels: {} }));
    renderAt("/labels");
    expect(await screen.findByText("No label pools yet")).toBeInTheDocument();
    const adminLink = screen.getByRole("link", { name: /Create your first pool/ });
    expect(adminLink).toHaveAttribute("href", "/admin/labels");
    // The create button is disabled without pools.
    expect(screen.getByRole("button", { name: "New label" })).toBeDisabled();
  });

  it("creates a label from New label", async () => {
    installLabelsApi(makeDb());
    renderAt("/labels");
    const user = userEvent.setup();
    await screen.findByRole("link", { name: "Transformers" });
    await user.click(screen.getByRole("button", { name: "New label" }));
    expect(await screen.findByRole("dialog", { name: "Create label" })).toBeInTheDocument();
  });
});
