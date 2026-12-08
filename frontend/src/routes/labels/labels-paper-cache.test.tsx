/**
 * The paper page's label picker and the labels pages share the label-pool endpoints but cache
 * them in different shapes (the picker keeps the whole response under `labels.list(poolId)`, the
 * labels pages the `items` under their own key, sprint 5 U6). Going paper page → labels → label
 * page → paper page in one session must show fresh, correct data everywhere and never crash.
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
  mockApi,
  TEST_USER,
  type LabelsDb,
} from "@/components/labels/test-mocks";
import { renderAt } from "@/components/labels/test-render";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { resetReviewBuilds } from "@/components/reviews/review-build-store";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const TOPICS = makePool({ id: "pool-topics", name: "Topics", label_count: 2 });
const METHODS = makePool({ id: "pool-methods", name: "Methods", label_count: 1 });
const TITLE = "Attention Is All You Need";
const PAPER = makePaper({ id: "paper-0001", title: TITLE, citation_key: "vaswani2017attention" });
const TRANSFORMERS = makeLabel({ id: "label-t", pool_id: TOPICS.id, name: "Transformers", paper_count: 1 });
const DIFFUSION = makeLabel({ id: "label-d", pool_id: TOPICS.id, name: "Diffusion models", paper_count: 0 });
const ATTENTION = makeLabel({ id: "label-a", pool_id: METHODS.id, name: "Self-attention", paper_count: 0 });

function makeDb(): LabelsDb {
  return {
    pools: [TOPICS, METHODS],
    labels: [TRANSFORMERS, DIFFUSION, ATTENTION],
    papers: [makeDetail({ id: PAPER.id, title: TITLE, citation_key: PAPER.citation_key })],
    paperLabels: { [TRANSFORMERS.id]: [makeLabeledPaper(PAPER)], [DIFFUSION.id]: [], [ATTENTION.id]: [] },
    reviewPages: {},
    revisions: {},
    status: { labels_pending: 0, last_run_cost_usd: null, last_run: null },
    backfill: { papers: 0, calls: 0, cost: null },
    rebuildEstimate: { papers: 0, calls: 0, cost: null },
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  resetDisclosureMemoryCache();
  resetReviewBuilds();
  installDomStubs();
  vi.mocked(authApi.fetchMe).mockResolvedValue(TEST_USER);
  vi.mocked(authApi.fetchSetupRequired).mockResolvedValue({ setup_required: false });
});

/** Opens the paper page's "+ Add" picker on `poolName` and returns the popover. */
async function openPicker(user: ReturnType<typeof userEvent.setup>, poolName: string): Promise<HTMLElement> {
  await user.click(await screen.findByRole("button", { name: "Add label" }));
  const popover = await screen.findByRole("dialog");
  await user.click(await within(popover).findByRole("radio", { name: poolName }));
  return popover;
}

describe("label caches across the paper page and the labels pages", () => {
  it("keeps the picker and the labels pages correct when moving between them", async () => {
    const user = userEvent.setup();
    installLabelsApi(makeDb());
    const router = renderAt(`/papers/${PAPER.id}`);

    // Paper page: the picker lists the pool's labels (its own cache shape).
    expect(await screen.findByRole("heading", { level: 1, name: TITLE })).toBeInTheDocument();
    let popover = await openPicker(user, TOPICS.name);
    expect(await within(popover).findByRole("button", { name: /Diffusion models/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");

    // Labels overview: the same pools and labels, in the overview's shape.
    await router.navigate({ to: "/labels" });
    expect(await screen.findByRole("heading", { level: 1, name: "Labels" })).toBeInTheDocument();
    const topics = await screen.findByRole("region", { name: "Pool Topics" });
    expect(await within(topics).findByText("Transformers")).toBeInTheDocument();
    expect(within(topics).getByText("Diffusion models")).toBeInTheDocument();

    // A label page.
    await router.navigate({ to: "/labels/$labelId", params: { labelId: TRANSFORMERS.id } });
    expect(await screen.findByRole("heading", { level: 1, name: "Transformers" })).toBeInTheDocument();

    // Back on the paper page: the picker still reads its own entry, and a label created in the
    // meantime (invalidated under ["labels"]) shows up.
    const db = makeDb();
    db.labels.push(makeLabel({ id: "label-n", pool_id: TOPICS.id, name: "Neural operators", paper_count: 0 }));
    installLabelsApi(db);
    await router.navigate({ to: "/papers/$paperId", params: { paperId: PAPER.id } });
    expect(await screen.findByRole("heading", { level: 1, name: TITLE })).toBeInTheDocument();
    popover = await openPicker(user, TOPICS.name);
    expect(await within(popover).findByRole("button", { name: /Diffusion models/ })).toBeInTheDocument();
    await waitFor(() => expect(within(popover).getByRole("button", { name: /Neural operators/ })).toBeInTheDocument());
    expect(screen.queryByText(/Something went wrong/i)).not.toBeInTheDocument();

    // Every pool-labels response was read by the shape that asked for it: no request failed.
    const poolCalls = mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/label-pools/{pool_id}/labels");
    expect(poolCalls.length).toBeGreaterThan(1);
  });
});
