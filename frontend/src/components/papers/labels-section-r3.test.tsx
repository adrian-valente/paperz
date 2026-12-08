/**
 * R3 tests for the labels line of the paper header (`labels-section.tsx`): a manual pool
 * (`auto_label = false`, e.g. "My labels") is offered by "+ Add" like any pool (pick existing or
 * create a new label), and its chips carry **no LLM markers** (no spark, no "suggested by the
 * LLM") — the LLM never labels a manual pool.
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
  return renderInRouter(<PaperLabelsRow paper={paper} />);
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

describe("PaperLabelsRow — manual pools (R3)", () => {
  it("shows no LLM markers on a manual pool's chips", async () => {
    await renderSection();
    const mineRow = await screen.findByTestId(`pool-row-${POOL_MINE.id}`);
    const chip = within(mineRow).getByText("AI Benchmark").closest("[data-label-id]") as HTMLElement;
    expect(chip.dataset.source).toBe("human");
    expect(within(mineRow).queryByText("(suggested by the LLM)")).toBeNull();
    // The auto-labelled pool keeps its markers for contrast.
    const topicsRow = screen.getByTestId(`pool-row-${POOL_TOPICS.id}`);
    expect(within(topicsRow).getByText("(suggested by the LLM)")).toBeInTheDocument();
  });

  it("offers 'create new label' in the manual pool and POSTs pool_id+name", async () => {
    const user = userEvent.setup();
    await renderSection();
    await user.click(await screen.findByRole("button", { name: "Add label" }));
    const popover = await screen.findByRole("dialog");
    await user.click(within(popover).getByRole("radio", { name: POOL_MINE.name }));
    await user.type(within(popover).getByLabelText(`Search labels in ${POOL_MINE.name}`), "New benchmark suite");
    await user.click(await within(popover).findByRole("button", { name: /Create “New benchmark suite”/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/labels", {
        params: { path: { paper_id: "paper-1" } },
        body: { pool_id: POOL_MINE.id, name: "New benchmark suite" },
      }),
    );
  });
});
