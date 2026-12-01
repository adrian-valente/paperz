/**
 * Graph page tests (`/graph`, design §9.2): the page fetches `GET /api/v1/graph/local`
 * (ego scope from `?center=&hops=`, library scope without a center), maps the response to
 * elements through the (faked) Cytoscape adapter — marking the ego center node — applies the
 * per-type edge filters, switches layouts (fcose / by-year lane layout, passing the center id)
 * and hops, and opens the side panel with the authors and tldr from `GET /papers/{id}` when a
 * node is tapped. The API is mocked via `@/lib/api`; the canvas adapter is faked via
 * `@/graph/cytoscape-adapter`, so no real canvas is rendered.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { components } from "@/api/schema";
import * as authApi from "@/api/auth-api";
import type { GraphLayoutName } from "@/graph/adapter";
import { CENTER_NODE_DIAMETER, type GraphElement } from "@/graph/mapping";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  makeAuthor,
  makeDetail,
  makeLabel,
  makePool,
  mockApi,
  ok,
  fail,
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

/** The fake Cytoscape adapter: records elements, layouts and selections instead of rendering. */
const hoisted = vi.hoisted(() => {
  class FakeAdapter {
    static instances: FakeAdapter[] = [];
    elements: GraphElement[] = [];
    layouts: { layout: GraphLayoutName; animate: boolean; centerId: string | null }[] = [];
    selections: (string | null)[] = [];
    destroyed = false;
    private handler: ((nodeId: string | null) => void) | null = null;
    constructor(public container: HTMLElement) {
      FakeAdapter.instances.push(this);
    }
    setElements(elements: readonly GraphElement[]): void {
      this.elements = [...elements];
    }
    runLayout(layout: GraphLayoutName, options: { animate: boolean; centerId?: string | null }): void {
      this.layouts.push({ layout, animate: options.animate, centerId: options.centerId ?? null });
    }
    onTapNode(handler: (nodeId: string | null) => void): () => void {
      this.handler = handler;
      return () => {
        this.handler = null;
      };
    }
    selectNode(nodeId: string | null): void {
      this.selections.push(nodeId);
    }
    fit(): void {}
    destroy(): void {
      this.destroyed = true;
    }
    /** Test helper: simulate a tap on a node (or the background with null). */
    tap(nodeId: string | null): void {
      this.handler?.(nodeId);
    }
  }
  return { FakeAdapter };
});

vi.mock("@/graph/cytoscape-adapter", () => ({
  createCytoscapeAdapter: (container: HTMLElement) => new hoisted.FakeAdapter(container),
}));

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

type LocalGraphResponse = components["schemas"]["LocalGraphResponse"];

const CENTER = "11111111-1111-4111-8111-111111111111";
const REFERENCE = "22222222-2222-4222-8222-222222222222";
const DEPTH2 = "33333333-3333-4333-8333-333333333333";

const POOL_TOPICS = makePool({ id: "pool-topics", name: "Topics" });
const L_GNN = makeLabel({ id: "label-gnn", pool_id: POOL_TOPICS.id, name: "GNNs" });
const L_TRANSFORMERS = makeLabel({ id: "label-transformers", pool_id: POOL_TOPICS.id, name: "Transformers" });

const GRAPH: LocalGraphResponse = {
  node_cap: 2000,
  truncated: false,
  nodes: [
    {
      id: CENTER,
      title: "Attention Is All You Need",
      year: 2017,
      primary_type: { key: "method", name: "Method / tool / algorithm" },
      status: "ready",
      in_library_citations: 3,
      label_ids: [L_GNN.id],
    },
    {
      id: REFERENCE,
      title: "Deep Residual Learning",
      year: 2016,
      primary_type: { key: "method", name: "Method / tool / algorithm" },
      status: "ready",
      in_library_citations: 12,
      label_ids: [],
    },
    {
      id: DEPTH2,
      title: "ImageNet Classification",
      year: 2012,
      primary_type: null,
      status: "needs_pdf",
      in_library_citations: 40,
      label_ids: [L_GNN.id],
    },
  ],
  edges: [
    { source: CENTER, target: REFERENCE, types: ["uses_method"] },
    { source: REFERENCE, target: DEPTH2, types: ["builds_on", "compares_against"] },
    { source: CENTER, target: DEPTH2, types: [] },
  ],
};

const CENTER_DETAIL = makeDetail({
  id: CENTER,
  title: "Attention Is All You Need",
  status: "ready",
  summary: {
    tldr: "The Transformer dispenses with recurrence entirely.",
    type_key: "method",
    type_version: 1,
    version: 1,
    stale: false,
  },
});

/** The query params of the last `GET /api/v1/graph/local` call. */
let lastGraphQuery: Record<string, unknown> | null = null;
/** The paper detail the mocked `GET /api/v1/papers/{paper_id}` returns for the center paper. */
let currentDetail = CENTER_DETAIL;

function installFakeGraphApi(graph: LocalGraphResponse = GRAPH, detail: typeof CENTER_DETAIL = CENTER_DETAIL) {
  currentDetail = detail;
  mockApi.GET.mockImplementation((path: string, options?: {
    params?: { path?: { paper_id?: string; pool_id?: string }; query?: Record<string, unknown> };
  }) => {
    if (path === "/api/v1/graph/local") {
      const query = options?.params?.query ?? {};
      lastGraphQuery = query;
      if (query.scope === "ego" && query.center == null) {
        return Promise.resolve(fail(422, "scope=ego requires a center paper id"));
      }
      return Promise.resolve(ok(graph));
    }
    if (path === "/api/v1/papers/{paper_id}") {
      const id = options?.params?.path?.paper_id;
      return Promise.resolve(id === CENTER ? ok(currentDetail) : fail(404, "paper not found"));
    }
    if (path === "/api/v1/label-pools") {
      return Promise.resolve(ok({ items: [POOL_TOPICS] }));
    }
    if (path === "/api/v1/label-pools/{pool_id}/labels") {
      const poolId = options?.params?.path?.pool_id;
      const labels = [L_GNN, L_TRANSFORMERS].filter((label) => label.pool_id === poolId);
      return Promise.resolve(ok({ items: labels, next_cursor: null }));
    }
    return Promise.resolve(fail(404, `no fake for GET ${path}`));
  });
}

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

function adapter(): InstanceType<typeof hoisted.FakeAdapter> {
  const instance = hoisted.FakeAdapter.instances.at(-1);
  if (instance == null) throw new Error("no adapter created");
  return instance;
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  hoisted.FakeAdapter.instances = [];
  lastGraphQuery = null;
  currentDetail = CENTER_DETAIL;
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeGraphApi();
});

describe("GraphPage — data loading and mapping", () => {
  it("loads the ego graph for ?center=&hops=2 and maps nodes/edges to adapter elements", async () => {
    renderAt(`/graph?center=${CENTER}&hops=2`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    expect(lastGraphQuery).toEqual({ scope: "ego", center: CENTER, hops: 2 });

    const elements = adapter().elements;
    const nodes = elements.filter((el) => el.data.kind === "node");
    const edges = elements.filter((el) => el.data.kind === "edge");
    expect(nodes).toHaveLength(3);
    expect(edges).toHaveLength(3);

    const center = nodes.find((el) => el.data.id === CENTER);
    expect(center?.data.color).toBe("#8b5cf6"); // method
    expect(center?.data.borderStyle).toBe("solid");
    expect(center?.data.diameter).toBeGreaterThan(14);
    const needsPdf = nodes.find((el) => el.data.id === DEPTH2);
    expect(needsPdf?.data.borderStyle).toBe("dashed");
    expect(needsPdf?.data.color).toBe("#9ca3af"); // unclassified

    const typed = edges.find((el) => el.data.id === `${CENTER}->${REFERENCE}`);
    expect(typed?.data.color).toBe("#8b5cf6"); // uses_method
    const unclassified = edges.find((el) => el.data.id === `${CENTER}->${DEPTH2}`);
    expect(unclassified?.data.color).toBe("#d1d5db");

    expect(adapter().layouts.at(-1)).toEqual({ layout: "fcose", animate: true, centerId: CENTER });
  });

  it("loads the whole library when no center is given", async () => {
    renderAt("/graph");
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    expect(lastGraphQuery).toEqual({ scope: "library", center: null, hops: 1 });
    // library scope: no center marking, no center id passed to the layout
    expect(
      adapter()
        .elements.filter((el) => el.data.kind === "node")
        .every((el) => el.data.isCenter === false),
    ).toBe(true);
    expect(adapter().layouts.at(-1)?.centerId).toBeNull();
  });

  it("shows a truncation alert when the API capped the graph", async () => {
    installFakeGraphApi({ ...GRAPH, truncated: true, node_cap: 2000 });
    renderAt("/graph");
    expect(await screen.findByText(/Graph truncated/)).toBeInTheDocument();
    expect(screen.getByText(/at most 2000 nodes/)).toBeInTheDocument();
  });
});

describe("GraphPage — controls", () => {
  it("filters edges per citation type, keeping multi-type edges while one type is on", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    await user.click(screen.getByRole("button", { name: /Uses method/ }));
    let edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${REFERENCE}->${DEPTH2}`, `${CENTER}->${DEPTH2}`]);

    // Toggling "Builds on" off keeps the multi-type edge via "compares_against"; toggling that
    // off too removes it, leaving only the unclassified edge.
    await user.click(screen.getByRole("button", { name: /Builds on/ }));
    edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${REFERENCE}->${DEPTH2}`, `${CENTER}->${DEPTH2}`]);
    await user.click(screen.getByRole("button", { name: /Compares against/ }));
    edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${CENTER}->${DEPTH2}`]);

    // The unclassified toggle removes the last edge.
    await user.click(screen.getByRole("button", { name: /Unclassified/ }));
    edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([]);
    // Nodes are never filtered out.
    expect(adapter().elements.filter((el) => el.data.kind === "node")).toHaveLength(3);
  });

  it("switches the layout to by-year", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await user.click(screen.getByRole("button", { name: /By year/ }));
    expect(adapter().layouts.at(-1)?.layout).toBe("by-year");
  });

  it("passes the ego center id to every layout run, and null in library scope", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    expect(adapter().layouts.at(-1)).toEqual({ layout: "fcose", animate: true, centerId: CENTER });
    await user.click(screen.getByRole("button", { name: /By year/ }));
    expect(adapter().layouts.at(-1)).toEqual({ layout: "by-year", animate: true, centerId: CENTER });
  });

  it("marks the center node (isCenter, center diameter, label) in ego mode", async () => {
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    const center = adapter().elements.find((el) => el.data.id === CENTER);
    const other = adapter().elements.find((el) => el.data.id === REFERENCE);
    expect(center?.data.isCenter).toBe(true);
    expect(center?.data.diameter).toBeGreaterThanOrEqual(CENTER_NODE_DIAMETER);
    expect(center?.data.label).toBe("Attention Is All You Need");
    expect(other?.data.isCenter).toBe(false);
  });

  it("switches hops via the search params and refetches", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(lastGraphQuery?.hops).toBe(1));
    await user.click(screen.getByRole("link", { name: /2 hops/ }));
    await waitFor(() => expect(lastGraphQuery).toEqual({ scope: "ego", center: CENTER, hops: 2 }));
  });

  it("links back to the whole library from an ego view", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await user.click(screen.getByRole("link", { name: /Whole library/ }));
    await waitFor(() => expect(lastGraphQuery?.scope).toBe("library"));
  });
});

describe("GraphPage — side panel", () => {
  it("opens on node tap with title, type, tldr and links to the paper", async () => {
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    act(() => adapter().tap(CENTER));
    const panel = await screen.findByRole("complementary", { name: /Selected paper/ });
    expect(panel).toHaveTextContent("Attention Is All You Need");
    expect(panel).toHaveTextContent("2017");
    expect(panel).toHaveTextContent("Method / tool / algorithm");
    expect(panel).toHaveTextContent("3 in-library citations");
    // tldr arrives from GET /papers/{id}.
    expect(await screen.findByText(/The Transformer dispenses with recurrence/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open paper/ })).toHaveAttribute(
      "href",
      `/papers/${CENTER}`,
    );
    expect(screen.getByRole("link", { name: /Center graph here/ })).toHaveAttribute(
      "href",
      `/graph?center=${CENTER}&hops=1`,
    );
    // The adapter was told to select the node.
    expect(adapter().selections).toContain(CENTER);
  });

  it("closes the panel when the close button is clicked or the background is tapped", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    act(() => adapter().tap(REFERENCE));
    expect(await screen.findByRole("complementary", { name: /Selected paper/ })).toBeInTheDocument();

    act(() => adapter().tap(null));
    await waitFor(() =>
      expect(screen.queryByRole("complementary", { name: /Selected paper/ })).not.toBeInTheDocument(),
    );

    act(() => adapter().tap(REFERENCE));
    await screen.findByRole("complementary", { name: /Selected paper/ });
    await user.click(screen.getByRole("button", { name: /Close panel/ }));
    await waitFor(() =>
      expect(screen.queryByRole("complementary", { name: /Selected paper/ })).not.toBeInTheDocument(),
    );
  });
});

describe("GraphPage — side panel authors", () => {
  const cases: { authors: string[]; expected: string }[] = [
    { authors: [], expected: "No authors listed." },
    { authors: ["Ada Lovelace"], expected: "Ada Lovelace" },
    { authors: ["Ada Lovelace", "Bob Ross", "Carol Danvers"], expected: "Ada Lovelace, Bob Ross, Carol Danvers" },
    { authors: ["A One", "B Two", "C Three", "D Four", "E Five"], expected: "A One, B Two, C Three et al. (5)" },
  ];

  for (const { authors, expected } of cases) {
    it(`shows "${expected}" for ${authors.length} author(s), above the tldr`, async () => {
      installFakeGraphApi(
        GRAPH,
        makeDetail({
          id: CENTER,
          title: "Attention Is All You Need",
          authors: authors.map((name) => makeAuthor(name)),
          summary: {
            tldr: "The Transformer dispenses with recurrence entirely.",
            type_key: "method",
            type_version: 1,
            version: 1,
            stale: false,
          },
        }),
      );
      renderAt(`/graph?center=${CENTER}`);
      await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

      act(() => adapter().tap(CENTER));
      const panel = await screen.findByRole("complementary", { name: /Selected paper/ });
      expect(await screen.findByText(expected)).toBeInTheDocument();
      // the authors block sits above the tldr block in the panel
      const text = panel.textContent ?? "";
      expect(text.indexOf("Authors")).toBeGreaterThanOrEqual(0);
      expect(text.indexOf("Authors")).toBeLessThan(text.indexOf("TL;DR"));
      expect(text.indexOf(expected)).toBeGreaterThan(text.indexOf("Authors"));
      expect(text.indexOf(expected)).toBeLessThan(text.indexOf("TL;DR"));
    });
  }
});

describe("GraphPage — highlight label (T36)", () => {
  /** The `dimmed` flags of the current adapter node elements, by node id. */
  function dimmedByNode(): Record<string, boolean> {
    const out: Record<string, boolean> = {};
    for (const el of adapter().elements) {
      if (el.data.kind === "node") out[String(el.data.id)] = el.data.dimmed === true;
    }
    return out;
  }

  async function pickHighlight(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("combobox", { name: "Highlight pool" }));
    await user.click(await screen.findByRole("option", { name: "Topics" }));
    await user.click(screen.getByRole("button", { name: "Highlight label" }));
    await user.click(await screen.findByRole("button", { name: /GNNs/ }));
  }

  it("dims the nodes without the highlighted label and keeps the others, in both layouts", async () => {
    const user = userEvent.setup();
    renderAt("/graph");
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    // No highlight yet: nothing dimmed.
    expect(Object.values(dimmedByNode())).toEqual([false, false, false]);

    await pickHighlight(user);
    await waitFor(() => expect(dimmedByNode()[CENTER]).toBe(false));
    expect(dimmedByNode()).toEqual({ [CENTER]: false, [REFERENCE]: true, [DEPTH2]: false });

    // Switching to the by-year layout keeps the highlight (it is element data, not layout state).
    await user.click(screen.getByRole("button", { name: /By year/ }));
    await waitFor(() => expect(adapter().layouts.at(-1)?.layout).toBe("by-year"));
    expect(dimmedByNode()).toEqual({ [CENTER]: false, [REFERENCE]: true, [DEPTH2]: false });

    // And back to fcose.
    await user.click(screen.getByRole("button", { name: /Force/ }));
    await waitFor(() => expect(adapter().layouts.at(-1)?.layout).toBe("fcose"));
    expect(dimmedByNode()).toEqual({ [CENTER]: false, [REFERENCE]: true, [DEPTH2]: false });
  });

  it("clearing the highlight from the controls restores full opacity", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await pickHighlight(user);
    await waitFor(() => expect(dimmedByNode()[REFERENCE]).toBe(true));
    await user.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(Object.values(dimmedByNode())).toEqual([false, false, false]));
  });

  it("the existing edge-type filters still work while a label is highlighted", async () => {
    const user = userEvent.setup();
    renderAt("/graph");
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await pickHighlight(user);
    await waitFor(() => expect(dimmedByNode()[REFERENCE]).toBe(true));
    await user.click(screen.getByRole("button", { name: /Uses method/ }));
    const edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${REFERENCE}->${DEPTH2}`, `${CENTER}->${DEPTH2}`]);
    // Node dimming is untouched by the edge filter.
    expect(dimmedByNode()[REFERENCE]).toBe(true);
  });
});
