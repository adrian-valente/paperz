/**
 * R3 tests for the paper page's labels section (`labels-section.tsx`): a manual pool
 * (`auto_label = false`, e.g. "My labels") shows the same "Add label" picker (pick existing or
 * create a new label) as any pool, a "manual" badge, and **no LLM markers** on its chips (no
 * "LLM"/"you" source suffix, no "from abstract" hint) — the LLM never labels a manual pool.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { components } from "@/api/schema";
import { PaperLabelsSection } from "@/components/papers/labels-section";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  makeLabel,
  makePool,
  mockApi,
  ok,
} from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

type PaperDetail = components["schemas"]["PaperDetail"];
type PaperLabelOut = components["schemas"]["PaperLabelOut"];

const POOL_TOPICS = makePool({ id: "pool-topics", name: "Topics" });
const POOL_MINE = makePool({
  id: "pool-mine",
  name: "My labels",
  auto_label: false,
  description: "Labels you put on papers yourself; never assigned automatically.",
});
const POOLS = [POOL_TOPICS, POOL_MINE];

const L_GNN = makeLabel({ id: "label-gnn", pool_id: POOL_TOPICS.id, name: "GNNs" });
const L_BENCH = makeLabel({ id: "label-bench", pool_id: POOL_MINE.id, name: "AI Benchmark", created_by: "user" });
const POOL_LABELS = [L_GNN, L_BENCH];

function paperLabel(overrides: Partial<PaperLabelOut>): PaperLabelOut {
  return {
    label_id: "label-x",
    name: "X",
    pool_id: POOL_TOPICS.id,
    pool_name: POOL_TOPICS.name,
    source: "llm",
    confidence: null,
    rationale: null,
    basis: null,
    rejected: false,
    ...overrides,
  };
}

const PAPER: PaperDetail = {
  ...makeDetail({ id: "paper-1", title: "A paper about GNNs" }),
  labels: [
    {
      pool_id: POOL_TOPICS.id,
      pool_name: POOL_TOPICS.name,
      labels: [
        paperLabel({
          label_id: L_GNN.id,
          name: L_GNN.name,
          source: "llm",
          confidence: 0.9,
          rationale: "Proposes a GNN.",
          basis: "full_text",
        }),
      ],
    },
    {
      pool_id: POOL_MINE.id,
      pool_name: POOL_MINE.name,
      labels: [
        paperLabel({
          label_id: L_BENCH.id,
          name: L_BENCH.name,
          pool_id: POOL_MINE.id,
          pool_name: POOL_MINE.name,
          source: "human",
          basis: null,
        }),
      ],
    },
  ],
};

function renderSection(paper: PaperDetail = PAPER) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => (
      <QueryClientProvider client={queryClient}>
        <PaperLabelsSection paper={paper} />
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  render(<RouterProvider router={router} />);
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  installFakeBackend({ papers: [PAPER], pools: POOLS, poolLabels: POOL_LABELS });
  mockApi.POST.mockResolvedValue(ok(paperLabel({})));
  mockApi.DELETE.mockResolvedValue({
    data: undefined,
    error: undefined,
    response: new Response(null, { status: 204 }),
  });
});

describe("PaperLabelsSection — manual pools (R3)", () => {
  it("shows the picker and a 'manual' badge in the manual pool row, but no LLM markers on its chips", async () => {
    renderSection();
    const mineRow = await screen.findByTestId(`pool-row-${POOL_MINE.id}`);
    // Same picker as any pool, including "create new label".
    expect(
      within(mineRow).getByRole("button", { name: `Add label in ${POOL_MINE.name}` }),
    ).toBeInTheDocument();
    expect(within(mineRow).getByText("manual")).toBeInTheDocument();
    // The chip is there, but without the source suffix ("you"/"LLM") — no LLM markers.
    const chip = within(mineRow).getByText("AI Benchmark").closest("[data-label-id]") as HTMLElement;
    expect(chip).not.toBeNull();
    expect(chip.dataset.source).toBe("human");
    expect(within(mineRow).queryByText("you")).toBeNull();
    expect(within(mineRow).queryByText("LLM")).toBeNull();
    expect(within(mineRow).queryByText("from abstract")).toBeNull();
    // The auto-labelled pool's row keeps its markers for contrast.
    const topicsRow = screen.getByTestId(`pool-row-${POOL_TOPICS.id}`);
    expect(within(topicsRow).getByText("LLM")).toBeInTheDocument();
  });

  it("offers 'create new label' in the manual pool's picker and POSTs pool_id+name", async () => {
    const user = userEvent.setup();
    renderSection();
    const mineRow = await screen.findByTestId(`pool-row-${POOL_MINE.id}`);
    await user.click(within(mineRow).getByRole("button", { name: `Add label in ${POOL_MINE.name}` }));
    const input = await screen.findByLabelText(`Search labels in ${POOL_MINE.name}`);
    await user.type(input, "New benchmark suite");
    await user.click(await screen.findByRole("button", { name: /Create “New benchmark suite”/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { pool_id: POOL_MINE.id, name: "New benchmark suite" },
      }),
    );
  });
});
