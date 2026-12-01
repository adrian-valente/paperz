/**
 * Tests for the paper page's labels section (`labels-section.tsx`, sprint 3 / T36): labels
 * grouped by pool with source markers and tooltip (confidence + rationale + "from abstract"
 * hint), remove (×) with the undo toast, re-add of a human-removed label, and the per-pool
 * "Add label" picker (search by name or alias, pick existing, or create a new label) which
 * posts to `POST /papers/{id}/labels`. The API client is mocked; mutations hit `mockApi`.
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
const POOL_ORGANISMS = makePool({ id: "pool-organisms", name: "Organisms" });
const POOL_METHODS = makePool({ id: "pool-methods", name: "Methods" });
const POOLS = [POOL_TOPICS, POOL_ORGANISMS, POOL_METHODS];

const L_GNN = makeLabel({
  id: "label-gnn",
  pool_id: POOL_TOPICS.id,
  name: "GNNs",
  aliases: ["graph neural networks"],
});
const L_TRANSFORMERS = makeLabel({ id: "label-transformers", pool_id: POOL_TOPICS.id, name: "Transformers" });
const L_ECOLI = makeLabel({ id: "label-ecoli", pool_id: POOL_ORGANISMS.id, name: "E. coli" });
const L_DIFFUSION = makeLabel({
  id: "label-diffusion",
  pool_id: POOL_METHODS.id,
  name: "Diffusion",
  aliases: ["diffusion models"],
});
const POOL_LABELS = [L_GNN, L_TRANSFORMERS, L_ECOLI, L_DIFFUSION];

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

// `makeDetail`'s `labels` override collides with `PaperListItem.labels` (chips), so the pool
// groups are assigned after building the detail.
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
          rationale: "The paper proposes a new GNN architecture.",
          basis: "full_text",
        }),
        paperLabel({
          label_id: L_TRANSFORMERS.id,
          name: L_TRANSFORMERS.name,
          source: "llm",
          confidence: 0.7,
          rationale: "Uses a transformer encoder.",
          rejected: true,
        }),
      ],
    },
    {
      pool_id: POOL_ORGANISMS.id,
      pool_name: POOL_ORGANISMS.name,
      labels: [
        paperLabel({
          label_id: L_ECOLI.id,
          name: L_ECOLI.name,
          pool_id: POOL_ORGANISMS.id,
          pool_name: POOL_ORGANISMS.name,
          source: "human",
          basis: "abstract",
        }),
      ],
    },
  ],
};

function renderSection(paper = PAPER) {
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

/** A successful 204 for `DELETE /papers/{id}/labels/{label_id}`. */
function noContent() {
  return {
    data: undefined,
    error: undefined,
    response: new Response(null, { status: 204 }),
  };
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  installFakeBackend({ papers: [PAPER], pools: POOLS, poolLabels: POOL_LABELS });
  mockApi.POST.mockResolvedValue(ok(paperLabel({})));
  mockApi.DELETE.mockResolvedValue(noContent());
});

describe("PaperLabelsSection — grouping and chips", () => {
  it("groups the paper's labels by pool, each with an Add-label picker", async () => {
    renderSection();
    const topicsRow = await screen.findByTestId(`pool-row-${POOL_TOPICS.id}`);
    expect(within(topicsRow).getByText("Topics")).toBeInTheDocument();
    expect(within(topicsRow).getByText("GNNs")).toBeInTheDocument();
    // The LLM source marker (also on the collapsed removed chip).
    expect(within(topicsRow).getAllByText("LLM").length).toBeGreaterThan(0);
    expect(
      within(topicsRow).getByRole("button", { name: `Add label in ${POOL_TOPICS.name}` }),
    ).toBeInTheDocument();

    const organismsRow = screen.getByTestId(`pool-row-${POOL_ORGANISMS.id}`);
    expect(within(organismsRow).getByText("E. coli")).toBeInTheDocument();
    expect(within(organismsRow).getByText("you")).toBeInTheDocument();

    // A pool with no labels on this paper still offers the picker.
    const methodsRow = screen.getByTestId(`pool-row-${POOL_METHODS.id}`);
    expect(
      within(methodsRow).getByRole("button", { name: `Add label in ${POOL_METHODS.name}` }),
    ).toBeInTheDocument();
  });

  it("carries source, confidence and rationale in the chip tooltip, plus the abstract hint", async () => {
    renderSection();
    const gnnChip = await screen.findByText("GNNs");
    const badge = gnnChip.closest("[data-label-id]") as HTMLElement;
    expect(badge.dataset.source).toBe("llm");
    expect(badge.title).toContain("Suggested by the LLM");
    expect(badge.title).toContain("Confidence 90%");
    expect(badge.title).toContain("The paper proposes a new GNN architecture.");

    const ecoliChip = screen.getByText("E. coli").closest("[data-label-id]") as HTMLElement;
    expect(ecoliChip.dataset.source).toBe("human");
    expect(ecoliChip.title).toContain("Added by you");
    expect(await screen.findByText("from abstract")).toBeInTheDocument();
  });

  it("shows a hint linking to the Labels view when there are no pools", async () => {
    installFakeBackend({ papers: [PAPER], pools: [], poolLabels: [] });
    renderSection(makeDetail({ id: "paper-2", labels: [] }));
    expect(await screen.findByText(/No label pools yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /create a pool in the Labels view/ })).toHaveAttribute(
      "href",
      "/labels",
    );
  });
});

describe("PaperLabelsSection — remove with undo", () => {
  it("DELETEs the label, shows the undo toast, and Undo re-POSTs the label", async () => {
    const user = userEvent.setup();
    renderSection();
    await screen.findByText("GNNs");
    await user.click(screen.getByRole("button", { name: "Remove label GNNs" }));
    await waitFor(() =>
      expect(mockApi.DELETE).toHaveBeenCalledWith(
        "/api/v1/papers/{paper_id}/labels/{label_id}",
        { params: { path: { paper_id: "paper-1", label_id: L_GNN.id } } },
      ),
    );
    // The undo toast appears.
    const toast = await screen.findByRole("status");
    expect(toast).toHaveTextContent("Removed label");
    expect(toast).toHaveTextContent("GNNs");
    await user.click(within(toast).getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { label_id: L_GNN.id },
      }),
    );
  });
});

describe("PaperLabelsSection — removed (LLM suggested) with re-add", () => {
  it("shows human-removed labels collapsed and re-adds on click", async () => {
    const user = userEvent.setup();
    renderSection();
    const removed = await screen.findByTestId("removed-labels");
    expect(removed).toHaveTextContent(/removed \(LLM suggested\)/);
    expect(removed).toHaveTextContent("Transformers");
    // Expand the collapsed list and re-add.
    await user.click(within(removed).getByText(/removed \(LLM suggested\)/));
    await user.click(await within(removed).findByRole("button", { name: "Re-add" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { label_id: L_TRANSFORMERS.id },
      }),
    );
  });
});

describe("PaperLabelsSection — Add label picker", () => {
  it("searches by alias and adds an existing label", async () => {
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole("button", { name: `Add label in ${POOL_METHODS.name}` }));
    const search = await screen.findByLabelText(`Search labels in ${POOL_METHODS.name}`);
    await user.type(search, "diffusion models"); // matches via the alias
    await user.click(await screen.findByRole("button", { name: /Diffusion/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { label_id: L_DIFFUSION.id },
      }),
    );
  });

  it("creates a new label in the pool when the search matches nothing", async () => {
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole("button", { name: `Add label in ${POOL_METHODS.name}` }));
    const search = await screen.findByLabelText(`Search labels in ${POOL_METHODS.name}`);
    await user.type(search, "Graph transformers");
    await user.click(await screen.findByRole("button", { name: /Create “Graph transformers”/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { pool_id: POOL_METHODS.id, name: "Graph transformers" },
      }),
    );
  });

  it("hides labels the paper already carries", async () => {
    const user = userEvent.setup();
    renderSection();
    await user.click(await screen.findByRole("button", { name: `Add label in ${POOL_TOPICS.name}` }));
    const popover = await screen.findByRole("dialog");
    // GNNs (on the paper) and Transformers (removed) are both excluded from the list.
    expect(within(popover).queryByRole("button", { name: /GNNs/ })).not.toBeInTheDocument();
    expect(within(popover).queryByRole("button", { name: /Transformers/ })).not.toBeInTheDocument();
  });
});
