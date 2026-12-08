/**
 * Tests for the labels line of the paper header (`labels-section.tsx`, sprint 3 / T36, sprint 5
 * A2): labels grouped by pool with the LLM marker and the tooltip (confidence + rationale +
 * "from abstract" hint), remove (×) with the undo toast, re-add of a human-removed label, and
 * "+ Add": the pool, then the search by name or alias (pick existing, or create a new label),
 * which posts to `POST /papers/{id}/labels`. The API client is mocked; mutations hit `mockApi`.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { components } from "@/api/schema";
import { PaperLabelsRow } from "@/components/papers/labels-section";
import { renderInRouter } from "@/components/papers/test-router";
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

function renderSection(paper = PAPER, stale: string | false = false) {
  return renderInRouter(<PaperLabelsRow paper={paper} stale={stale} />);
}

/** Opens "+ Add" on a pool and returns the popover. */
async function openAdd(user: ReturnType<typeof userEvent.setup>, poolName: string): Promise<HTMLElement> {
  await user.click(await screen.findByRole("button", { name: "Add label" }));
  const popover = await screen.findByRole("dialog");
  await user.click(await within(popover).findByRole("radio", { name: poolName }));
  return popover;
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

describe("PaperLabelsRow — grouping and chips", () => {
  it("groups the paper's labels by pool, with the LLM marker on LLM suggestions", async () => {
    await renderSection();
    const topicsRow = await screen.findByTestId(`pool-row-${POOL_TOPICS.id}`);
    expect(within(topicsRow).getByText("Topics")).toBeInTheDocument();
    expect(within(topicsRow).getByText("GNNs")).toBeInTheDocument();
    expect(within(topicsRow).getByText("(suggested by the LLM)")).toBeInTheDocument();

    const organismsRow = screen.getByTestId(`pool-row-${POOL_ORGANISMS.id}`);
    expect(within(organismsRow).getByText("E. coli")).toBeInTheDocument();
    expect(within(organismsRow).queryByText("(suggested by the LLM)")).not.toBeInTheDocument();

    // A pool without labels on this paper has no group, but "+ Add" offers it.
    expect(screen.queryByTestId(`pool-row-${POOL_METHODS.id}`)).not.toBeInTheDocument();
    const popover = await openAdd(userEvent.setup(), POOL_METHODS.name);
    expect(within(popover).getByLabelText(`Search labels in ${POOL_METHODS.name}`)).toBeInTheDocument();
  });

  it("says None yet when the paper has no labels", async () => {
    await renderSection(makeDetail({ id: "paper-2", labels: [] }));
    expect(screen.getByText("None yet")).toBeInTheDocument();
  });

  it("carries source, confidence and rationale in the chip tooltip, plus the abstract hint", async () => {
    await renderSection();
    const gnnChip = (await screen.findByText("GNNs")).closest("[title]") as HTMLElement;
    expect(gnnChip.closest("[data-label-id]")).toHaveAttribute("data-source", "llm");
    expect(gnnChip.title).toContain("Suggested by the LLM");
    expect(gnnChip.title).toContain("Confidence 90%");
    expect(gnnChip.title).toContain("The paper proposes a new GNN architecture.");

    const ecoliChip = screen.getByText("E. coli").closest("[title]") as HTMLElement;
    expect(ecoliChip.closest("[data-label-id]")).toHaveAttribute("data-source", "human");
    expect(ecoliChip.title).toContain("Added by you");
    expect(ecoliChip.title).toContain("title and abstract only");
  });

  it("points to the Labels view when there are no pools", async () => {
    installFakeBackend({ papers: [PAPER], pools: [], poolLabels: [] });
    await renderSection(makeDetail({ id: "paper-2", labels: [] }));
    await userEvent.click(screen.getByRole("button", { name: "Add label" }));
    expect(await screen.findByText(/No label pools yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Create a pool in Labels/ })).toHaveAttribute("href", "/labels");
  });

  it("marks an out-of-date labelling with one amber dot", async () => {
    const view = await renderSection(PAPER);
    expect(screen.queryByRole("img", { name: /out of date/ })).not.toBeInTheDocument();
    view.unmount();
    await renderSection(PAPER, "Labels out of date: the pool changed");
    expect(screen.getByRole("img", { name: "Labels out of date: the pool changed" })).toBeInTheDocument();
  });
});

describe("PaperLabelsRow — remove with undo", () => {
  it("DELETEs the label, shows the undo toast, and Undo re-POSTs the label", async () => {
    const user = userEvent.setup();
    await renderSection();
    await screen.findByText("GNNs");
    await user.click(screen.getByRole("button", { name: "Remove label GNNs" }));
    await waitFor(() =>
      expect(mockApi.DELETE).toHaveBeenCalledWith(
        "/api/v1/papers/{paper_id}/labels/{label_id}",
        { params: { path: { paper_id: "paper-1", label_id: L_GNN.id } } },
      ),
    );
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

describe("PaperLabelsRow — removed (LLM suggested) with re-add", () => {
  it("keeps human-removed labels behind one quiet button and re-adds on click", async () => {
    const user = userEvent.setup();
    await renderSection();
    const removed = await screen.findByTestId("removed-labels");
    expect(removed).toHaveTextContent(/removed \(LLM suggested\)/);
    expect(removed).toHaveTextContent("Transformers");
    await user.click(removed);
    await user.click(await screen.findByRole("button", { name: "Re-add" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { label_id: L_TRANSFORMERS.id },
      }),
    );
  });
});

describe("PaperLabelsRow — + Add", () => {
  it("searches by alias and adds an existing label", async () => {
    const user = userEvent.setup();
    await renderSection();
    const popover = await openAdd(user, POOL_METHODS.name);
    await user.type(within(popover).getByLabelText(`Search labels in ${POOL_METHODS.name}`), "diffusion models");
    await user.click(await within(popover).findByRole("button", { name: /Diffusion/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { label_id: L_DIFFUSION.id },
      }),
    );
  });

  it("creates a new label in the pool when the search matches nothing", async () => {
    const user = userEvent.setup();
    await renderSection();
    const popover = await openAdd(user, POOL_METHODS.name);
    await user.type(within(popover).getByLabelText(`Search labels in ${POOL_METHODS.name}`), "Graph transformers");
    await user.click(await within(popover).findByRole("button", { name: /Create “Graph transformers”/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { pool_id: POOL_METHODS.id, name: "Graph transformers" },
      }),
    );
  });

  it("hides labels the paper already carries", async () => {
    const user = userEvent.setup();
    await renderSection();
    const popover = await openAdd(user, POOL_TOPICS.name);
    await waitFor(() => expect(within(popover).queryByText(/Loading labels/)).not.toBeInTheDocument());
    // GNNs (on the paper) and Transformers (removed) are both excluded from the list.
    expect(within(popover).queryByRole("button", { name: /GNNs/ })).not.toBeInTheDocument();
    expect(within(popover).queryByRole("button", { name: /Transformers/ })).not.toBeInTheDocument();
  });
});
