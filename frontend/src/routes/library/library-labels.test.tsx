/**
 * Library labels tests (sprint 3 / T36, R4): the label filter is ONE combobox over the labels
 * of every active pool (no pool select) — each option shows the pool name next to the label,
 * searching matches names and aliases — and the selection is sent server-side as `label_id` to
 * `GET /api/v1/papers`. The table's Labels column renders the rows' chips truncated with "+N";
 * the filter state round-trips through the URL search params (`/library?label_id=…&type=…`),
 * and the removed controls' params (`status`, `pool_id`, …) are ignored. The API client is
 * mocked.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  makeLabel,
  makePool,
  mockApi,
  TEST_USER,
} from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const POOL_TOPICS = makePool({ id: "pool-topics", name: "Topics" });
const POOL_ORGANISMS = makePool({ id: "pool-organisms", name: "Organisms" });
const POOL_ARCHIVED = makePool({ id: "pool-archived", name: "Old pool", archived_at: "2026-01-01T00:00:00Z" });
const POOLS = [POOL_TOPICS, POOL_ORGANISMS, POOL_ARCHIVED];
const L_GNN = makeLabel({ id: "label-gnn", pool_id: POOL_TOPICS.id, name: "GNNs", aliases: ["graph neural networks"] });
const L_TRANSFORMERS = makeLabel({ id: "label-transformers", pool_id: POOL_TOPICS.id, name: "Transformers" });
const L_ECOLI = makeLabel({ id: "label-ecoli", pool_id: POOL_ORGANISMS.id, name: "E. coli" });
const L_ARCHIVED = makeLabel({ id: "label-archived", pool_id: POOL_ARCHIVED.id, name: "Archived label" });
const POOL_LABELS = [L_GNN, L_TRANSFORMERS, L_ECOLI, L_ARCHIVED];

function labelledPaper(id: string, title: string, poolId: string, labels: Array<[string, string]>) {
  return {
    ...makeDetail({ id, title, status: "ready", primary_type: { key: "method", name: "Method / tool / algorithm" } }),
    labels: [
      {
        pool_id: poolId,
        pool_name: POOLS.find((pool) => pool.id === poolId)?.name ?? null,
        labels: labels.map(([labelId, name]) => ({
          label_id: labelId,
          name,
          pool_id: poolId,
          source: "llm" as const,
          rejected: false,
        })),
      },
    ],
  };
}

const GNN_PAPER = labelledPaper("p-gnn", "Graph Neural Networks for Cities", POOL_TOPICS.id, [
  [L_GNN.id, L_GNN.name],
  [L_TRANSFORMERS.id, L_TRANSFORMERS.name],
]);
const MULTI_PAPER = labelledPaper("p-multi", "Many Labels Paper", POOL_TOPICS.id, [
  [L_TRANSFORMERS.id, L_TRANSFORMERS.name],
  ["label-extra-1", "Extra one"],
  ["label-extra-2", "Extra two"],
  ["label-extra-3", "Extra three"],
]);
const ECOLI_PAPER = labelledPaper("p-ecoli", "E. coli Gene Regulation", POOL_ORGANISMS.id, [[L_ECOLI.id, L_ECOLI.name]]);
const PLAIN_PAPER = makeDetail({ id: "p-plain", title: "An Unlabelled Paper", status: "ready" });

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

/** Last `GET /api/v1/papers` call's query parameters. */
function lastListQuery(): Record<string, unknown> {
  const calls = mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/papers");
  const last = calls[calls.length - 1];
  return (last?.[1] as { params: { query: Record<string, unknown> } }).params.query;
}

/** The router's current URL search params. */
function currentSearch(router: ReturnType<typeof renderAt>): Record<string, unknown> {
  return router.state.location.search as Record<string, unknown>;
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [GNN_PAPER, MULTI_PAPER, ECOLI_PAPER, PLAIN_PAPER],
    pools: POOLS,
    poolLabels: POOL_LABELS,
  });
});

describe("LibraryPage — labels column", () => {
  it("renders the rows' label chips, truncated with +N", async () => {
    renderAt("/library");
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });
    expect(screen.getByRole("columnheader", { name: "Labels" })).toBeInTheDocument();
    const gnnRow = screen.getByRole("row", { name: /Graph Neural Networks for Cities/ });
    const chips = within(gnnRow).getByTestId("label-chips");
    expect(within(chips).getByText("GNNs")).toBeInTheDocument();
    expect(within(chips).getByText("Transformers")).toBeInTheDocument();
    expect(within(chips).queryByText("+1")).not.toBeInTheDocument();

    const multiRow = screen.getByRole("row", { name: /Many Labels Paper/ });
    const multiChips = within(multiRow).getByTestId("label-chips");
    // 4 labels, 3 shown, "+1" for the rest.
    expect(within(multiChips).getByText("+1")).toBeInTheDocument();
    expect(within(multiChips).getByText("Extra two")).toBeInTheDocument();
    expect(within(multiChips).queryByText("Extra three")).not.toBeInTheDocument();

    // A paper without labels gets the placeholder (the Type column renders one too).
    const plainRow = screen.getByRole("row", { name: /An Unlabelled Paper/ });
    expect(within(plainRow).getAllByText("—").length).toBe(2);
    expect(within(plainRow).queryByTestId("label-chips")).not.toBeInTheDocument();
  });
});

describe("LibraryPage — label combobox across all pools", () => {
  it("lists the labels of every active pool with the pool name, archived pools excluded", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });
    await user.click(screen.getByRole("button", { name: "Filter by label" }));
    // Labels of both active pools are offered, each with its pool name; the archived pool's
    // label is not.
    expect(await screen.findByRole("button", { name: /GNNs/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /Transformers/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /E\. coli/ })).toBeVisible();
    expect(screen.getAllByText("Topics").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Organisms").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /Archived label/ })).not.toBeInTheDocument();
  });

  it("searches by name and by alias, and picking a label sends label_id (no pool_id)", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });

    await user.click(screen.getByRole("button", { name: "Filter by label" }));
    const search = await screen.findByLabelText("Filter by label search");
    // "graph neural networks" is an alias of GNNs (pool Topics).
    await user.type(search, "graph neural");
    await user.click(await screen.findByRole("button", { name: /GNNs/ }));
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_GNN.id));
    expect(lastListQuery().pool_id).toBeUndefined();
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: /Many Labels Paper/ })).not.toBeInTheDocument(),
    );
    expect(await screen.findByRole("link", { name: "Graph Neural Networks for Cities" })).toBeInTheDocument();
    // The button shows the selected label and stays pressed.
    const button = screen.getByRole("button", { name: "Filter by label" });
    expect(button).toHaveTextContent("GNNs");
    expect(button).toHaveAttribute("aria-pressed", "true");
  });

  it("a label of another pool is selectable directly (no pool select needed)", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });
    await user.click(screen.getByRole("button", { name: "Filter by label" }));
    await user.click(await screen.findByRole("button", { name: /E\. coli/ }));
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_ECOLI.id));
    expect(lastListQuery().pool_id).toBeUndefined();
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: /Graph Neural Networks for Cities/ })).not.toBeInTheDocument(),
    );
    expect(await screen.findByRole("link", { name: "E. coli Gene Regulation" })).toBeInTheDocument();
  });

  it("clearing back to all labels removes label_id", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });
    await user.click(screen.getByRole("button", { name: "Filter by label" }));
    await user.click(await screen.findByRole("button", { name: /GNNs/ }));
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_GNN.id));
    await user.click(screen.getByRole("button", { name: "Filter by label" }));
    await user.click(await screen.findByRole("button", { name: "All labels" }));
    await waitFor(() => expect(lastListQuery().label_id).toBeUndefined());
    expect(screen.getByRole("button", { name: "Filter by label" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });
});

describe("LibraryPage — filter state in the URL", () => {
  it("initializes the filters from the search params and sends them to the API; the removed params are ignored", async () => {
    renderAt(`/library?status=ready&pool_id=${POOL_TOPICS.id}&needs_pdf=true&show_unexplored=true&type=method&label_id=${L_GNN.id}`);
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });
    await waitFor(() => {
      const query = lastListQuery();
      expect(query.type).toBe("method");
      expect(query.label_id).toBe(L_GNN.id);
      // R4: the removed controls' params are ignored, not sent on.
      expect(query.status).toBeUndefined();
      expect(query.pool_id).toBeUndefined();
      expect(query.show_unexplored).toBeUndefined();
    });
    // The controls reflect the URL state.
    expect(screen.getByRole("button", { name: "Filter by label" })).toHaveTextContent("GNNs");
    expect(screen.getByRole("combobox", { name: "Type" })).toHaveTextContent("Method / tool / algorithm");
    expect(screen.queryByRole("combobox", { name: "Pool" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Status" })).not.toBeInTheDocument();
  });

  it("writes filter changes back to the URL (label_id only, no pool_id)", async () => {
    const user = userEvent.setup();
    const router = renderAt("/library");
    await screen.findByRole("link", { name: "Graph Neural Networks for Cities" });
    expect(currentSearch(router)).toEqual({});
    await user.click(screen.getByRole("button", { name: "Filter by label" }));
    await user.click(await screen.findByRole("button", { name: /GNNs/ }));
    await waitFor(() => expect(currentSearch(router).label_id).toBe(L_GNN.id));
    expect(currentSearch(router).pool_id).toBeUndefined();
    // And the API saw it.
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_GNN.id));
  });
});
