/**
 * The paper page's label picker and the labels pages share the vocabulary endpoint
 * (`GET /api/v1/labels`) but cache it in different shapes (the picker/overview/sidebar read
 * `["labels", …]` entries of their own). Going paper page → labels → label page → paper page in
 * one session must show fresh, correct data everywhere and never crash.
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

const TITLE = "Attention Is All You Need";
const PAPER = makePaper({ id: "paper-0001", title: TITLE, citation_key: "vaswani2017attention" });
const TRANSFORMERS = makeLabel({ id: "label-t", name: "Transformers", paper_count: 1 });
const DIFFUSION = makeLabel({ id: "label-d", name: "Diffusion models", paper_count: 0 });
const ATTENTION = makeLabel({ id: "label-a", name: "Self-attention", paper_count: 0 });

function makeDb(): LabelsDb {
  return {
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

/** Opens the paper page's "+ Add" picker and returns the popover. */
async function openPicker(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
  await user.click(await screen.findByRole("button", { name: "Add label" }));
  return await screen.findByRole("dialog");
}

describe("label caches across the paper page and the labels pages", () => {
  it("keeps the picker and the labels pages correct when moving between them", async () => {
    const user = userEvent.setup();
    installLabelsApi(makeDb());
    const router = renderAt(`/papers/${PAPER.id}`);

    // Paper page: the picker lists the vocabulary's labels.
    expect(await screen.findByRole("heading", { level: 1, name: TITLE })).toBeInTheDocument();
    let popover = await openPicker(user);
    expect(await within(popover).findByRole("button", { name: /Diffusion models/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");

    // Labels overview: the same vocabulary, in the overview's shape.
    await router.navigate({ to: "/labels" });
    expect(await screen.findByRole("heading", { level: 1, name: "Labels" })).toBeInTheDocument();
    const overview = await screen.findByRole("list", { name: "All labels" });
    expect(await within(overview).findByRole("link", { name: /^Transformers$/ })).toBeInTheDocument();
    expect(within(overview).getByRole("link", { name: /^Diffusion models$/ })).toBeInTheDocument();

    // A label page.
    await router.navigate({ to: "/labels/$labelId", params: { labelId: TRANSFORMERS.id } });
    expect(await screen.findByRole("heading", { level: 1, name: "Transformers" })).toBeInTheDocument();

    // Back on the paper page: the picker still works, and a label created in the meantime
    // (invalidated under ["labels"]) shows up.
    const db = makeDb();
    db.labels.push(makeLabel({ id: "label-n", name: "Neural operators", paper_count: 0 }));
    installLabelsApi(db);
    await router.navigate({ to: "/papers/$paperId", params: { paperId: PAPER.id } });
    expect(await screen.findByRole("heading", { level: 1, name: TITLE })).toBeInTheDocument();
    popover = await openPicker(user);
    expect(await within(popover).findByRole("button", { name: /Diffusion models/ })).toBeInTheDocument();
    await waitFor(() => expect(within(popover).getByRole("button", { name: /Neural operators/ })).toBeInTheDocument());
    expect(screen.queryByText(/Something went wrong/i)).not.toBeInTheDocument();

    // The vocabulary endpoint was fetched more than once (each view reads its own cache entry).
    const listCalls = mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/labels");
    expect(listCalls.length).toBeGreaterThan(1);
  });
});
