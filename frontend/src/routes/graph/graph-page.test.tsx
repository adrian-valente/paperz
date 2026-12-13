/**
 * Graph page tests (`/graph`, design §9.2): the page fetches `GET /api/v1/graph/local`
 * (ego scope from `?center=&hops=`, library scope without a center), maps the response to
 * elements through the (faked) Cytoscape adapter — marking the ego center node — applies the
 * per-type edge filters (the switches of the capsule's Legend), switches layouts (fcose / by-year
 * lane layout, passing the center id) and hops, and opens the selected-paper sheet with the
 * authors and tldr from `GET /papers/{id}` when a node is tapped. The API is mocked via
 * `@/lib/api`; the canvas adapter is faked via `@/graph/cytoscape-adapter` (lazily imported by
 * the canvas), so no real canvas is rendered.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { components } from "@/api/schema";
import * as authApi from "@/api/auth-api";
import type { GraphAdapterOptions, GraphLayoutName } from "@/graph/adapter";
import type { Insets } from "@/graph/viewport";
import type { GraphPalette } from "@/graph/graph-palette";
import { CENTER_NODE_DIAMETER, type GraphElement } from "@/graph/mapping";
import { getThemeStore } from "@/lib/theme";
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
import { readPaperListContext } from "@/components/papers/paper-list-context";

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
    focused: (string | null)[] = [];
    palettes: GraphPalette[] = [];
    zooms: number[] = [];
    fits = 0;
    destroyed = false;
    private handler: ((nodeId: string | null) => void) | null = null;
    constructor(
      public container: HTMLElement,
      public options: GraphAdapterOptions,
    ) {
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
    focusNode(nodeId: string | null): void {
      this.focused.push(nodeId);
    }
    setPalette(palette: GraphPalette): void {
      this.palettes.push(palette);
    }
    zoomBy(factor: number): void {
      this.zooms.push(factor);
    }
    fit(): void {
      this.fits += 1;
    }
    occlusions: { insets: Insets; reveal: readonly string[] }[] = [];
    setOcclusion(insets: Insets, options: { reveal: readonly string[]; animate: boolean }): void {
      this.occlusions.push({ insets, reveal: options.reveal });
    }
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
  createCytoscapeAdapter: (container: HTMLElement, options: GraphAdapterOptions) =>
    new hoisted.FakeAdapter(container, options),
}));

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

type LocalGraphResponse = components["schemas"]["LocalGraphResponse"];

const CENTER = "11111111-1111-4111-8111-111111111111";
const REFERENCE = "22222222-2222-4222-8222-222222222222";
const NEIGHBOUR = "33333333-3333-4333-8333-333333333333";
/** A reference node: cited by the centre, but not in the library. */
const REF_NODE = "44444444-4444-4444-8444-444444444444";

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
      in_library: true,
      in_library_citations: 3,
      label_ids: [L_GNN.id],
    },
    {
      id: REFERENCE,
      title: "Deep Residual Learning",
      year: 2016,
      primary_type: { key: "method", name: "Method / tool / algorithm" },
      status: "ready",
      in_library: true,
      in_library_citations: 12,
      label_ids: [],
    },
    {
      id: NEIGHBOUR,
      title: "ImageNet Classification",
      year: 2012,
      primary_type: null,
      status: "needs_pdf",
      in_library: true,
      in_library_citations: 40,
      label_ids: [L_GNN.id],
    },
    {
      id: REF_NODE,
      title: "Relational Inductive Biases",
      year: 2018,
      primary_type: { key: "theory", name: "Theory / formalization" },
      status: "unprocessed",
      in_library: false,
      in_library_citations: 5,
      label_ids: [],
    },
  ],
  edges: [
    { source: CENTER, target: REFERENCE, types: ["uses_method"] },
    { source: REFERENCE, target: NEIGHBOUR, types: ["builds_on", "compares_against"] },
    { source: CENTER, target: NEIGHBOUR, types: [] },
    { source: CENTER, target: REF_NODE, types: ["background"] },
  ],
};

const CENTER_DETAIL = makeDetail({
  id: CENTER,
  title: "Attention Is All You Need",
  status: "ready",
  in_library: true,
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
    expect(nodes).toHaveLength(4);
    expect(edges).toHaveLength(4);

    const center = nodes.find((el) => el.data.id === CENTER);
    expect(center?.data.color).toBe("#8b5cf6"); // method
    expect(center?.data.borderStyle).toBe("solid");
    expect(center?.data.diameter).toBeGreaterThan(14);
    const needsPdf = nodes.find((el) => el.data.id === NEIGHBOUR);
    expect(needsPdf?.data.borderStyle).toBe("dashed");
    expect(needsPdf?.data.color).toBe("#9ca3af"); // unclassified

    const typed = edges.find((el) => el.data.id === `${CENTER}->${REFERENCE}`);
    expect(typed?.data.color).toBe("#8b5cf6"); // uses_method
    const unclassified = edges.find((el) => el.data.id === `${CENTER}->${NEIGHBOUR}`);
    expect(unclassified?.data.color).toBe("#d1d5db");

    // The reference node is flagged and drawn smaller than any library node.
    const ref = nodes.find((el) => el.data.id === REF_NODE);
    expect(ref?.data.reference).toBe(true);
    expect(ref?.data.diameter).toBeLessThan(nodes.find((el) => el.data.id === CENTER)?.data.diameter ?? 0);
    expect(nodes.find((el) => el.data.id === REFERENCE)?.data.reference).toBe(false);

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

/** Opens the capsule's Legend popover (the edge switches). */
async function openLegend(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: /^Legend/ }));
  return screen.findByRole("group", { name: "Edge type filters" });
}

describe("GraphPage — controls", () => {
  it("filters edges per citation type, keeping multi-type edges while one type is on", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    await openLegend(user);
    await user.click(screen.getByRole("switch", { name: /Uses method/ }));
    let edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${REFERENCE}->${NEIGHBOUR}`, `${CENTER}->${NEIGHBOUR}`, `${CENTER}->${REF_NODE}`]);

    // Toggling "Builds on" off keeps the multi-type edge via "compares_against"; toggling that
    // off too removes it, leaving only the unclassified edge.
    await user.click(screen.getByRole("switch", { name: /Builds on/ }));
    edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${REFERENCE}->${NEIGHBOUR}`, `${CENTER}->${NEIGHBOUR}`, `${CENTER}->${REF_NODE}`]);
    await user.click(screen.getByRole("switch", { name: /Compares against/ }));
    edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${CENTER}->${NEIGHBOUR}`, `${CENTER}->${REF_NODE}`]);

    // The unclassified toggle removes the unclassified edge; the typed reference edge stays.
    await user.click(screen.getByRole("switch", { name: /Unclassified/ }));
    edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${CENTER}->${REF_NODE}`]);
    // Nodes are never filtered out.
    expect(adapter().elements.filter((el) => el.data.kind === "node")).toHaveLength(4);
    // The trigger says how many edge types are hidden.
    expect(screen.getByRole("button", { name: /Legend, 4 edge types hidden/ })).toBeInTheDocument();
  });

  it("shows each citation type's count in the graph and the node legend", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    const edges = await openLegend(user);
    expect(within(edges).getByRole("switch", { name: "Builds on" })).toBeChecked();
    expect(within(edges).getByText("Builds on").parentElement).toHaveTextContent("Builds on1");
    expect(within(edges).getByText("Supports").parentElement).toHaveTextContent("Supports0");
    // A type with no edge in this graph starts switched off (slide 06), without counting as hidden.
    expect(within(edges).getByRole("switch", { name: "Supports" })).not.toBeChecked();
    expect(within(edges).getByRole("switch", { name: "Supports" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /^Legend$/ })).toBeInTheDocument();
    const nodes = screen.getByRole("group", { name: "Node legend" });
    expect(nodes).toHaveTextContent("Method");
    expect(nodes).toHaveTextContent("size = cited in library");
    expect(nodes).toHaveTextContent("needs PDF");
  });

  it("switches the layout to by-year, passing the ego center id to every layout run", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    expect(adapter().layouts.at(-1)).toEqual({ layout: "fcose", animate: true, centerId: CENTER });
    await user.click(screen.getByRole("radio", { name: /By year/ }));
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
  it("opens on node tap with type, title, year, in-library citations, tldr and links", async () => {
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    act(() => adapter().tap(CENTER));
    const panel = await screen.findByRole("dialog", { name: /Attention Is All You Need/ });
    expect(panel).toHaveTextContent("Method / tool / algorithm");
    expect(panel).toHaveTextContent("2017");
    expect(panel).toHaveTextContent("cited by 3 in library");
    // tldr arrives from GET /papers/{id}.
    expect(await within(panel).findByText(/The Transformer dispenses with recurrence/)).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: /Open paper/ })).toHaveAttribute("href", `/papers/${CENTER}`);
    // The centre is already the centre: no "Center here".
    expect(within(panel).queryByRole("link", { name: /Center here/ })).not.toBeInTheDocument();
    // The adapter was told to select the node.
    expect(adapter().selections).toContain(CENTER);
    // Not modal: the capsule stays usable.
    expect(screen.getByRole("radio", { name: "By year" })).toBeEnabled();
  });

  it("offers Center here and how the centre cites the paper for a reference", async () => {
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    act(() => adapter().tap(REFERENCE));
    const panel = await screen.findByRole("dialog", { name: /Deep Residual Learning/ });
    expect(within(panel).getByRole("link", { name: /Center here/ })).toHaveAttribute(
      "href",
      `/graph?center=${REFERENCE}&hops=1`,
    );
    const citation = within(panel).getByRole("region", { name: "Citation" });
    expect(citation).toHaveTextContent("How Attention Is All You Need cites it");
    expect(citation).toHaveTextContent("Uses method / tool");
  });

  it("the centre chip of the capsule opens the centre", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await user.click(screen.getByRole("button", { name: /Centred on Attention Is All You Need/ }));
    expect(await screen.findByRole("dialog", { name: /Attention Is All You Need/ })).toBeInTheDocument();
  });

  it("closes the panel when the close button is clicked or the background is tapped", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));

    act(() => adapter().tap(REFERENCE));
    expect(await screen.findByRole("dialog", { name: /Deep Residual Learning/ })).toBeInTheDocument();

    act(() => adapter().tap(null));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    act(() => adapter().tap(REFERENCE));
    await screen.findByRole("dialog", { name: /Deep Residual Learning/ });
    await user.click(screen.getByRole("button", { name: /Close panel/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    // A reference node opens the quiet reference sheet instead.
    act(() => adapter().tap(REF_NODE));
    const refPanel = await screen.findByRole("dialog", { name: /Relational Inductive Biases/ });
    expect(refPanel).toHaveTextContent("Reference");
    expect(refPanel).toHaveTextContent("Not in your library");
    expect(within(refPanel).getByRole("link", { name: "Open" })).toHaveAttribute("href", `/papers/${REF_NODE}`);
    expect(within(refPanel).getByRole("button", { name: "Add to library" })).toBeInTheDocument();
    expect(within(refPanel).queryByText(/TL;DR/)).not.toBeInTheDocument();
  });

  it("opening the paper from the sheet records the graph's papers for J / K and the back link", async () => {
    window.sessionStorage.clear();
    const user = userEvent.setup();
    const router = renderAt(`/graph?center=${CENTER}&hops=1`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    act(() => adapter().tap(REFERENCE));
    const panel = await screen.findByRole("dialog", { name: /Deep Residual Learning/ });
    // Selecting a paper records nothing; opening it does.
    expect(readPaperListContext()).toBeNull();
    await user.click(within(panel).getByRole("link", { name: /Open paper/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/papers/${REFERENCE}`));
    // The walk order: the centre, then the most cited.
    expect(readPaperListContext()).toEqual({
      ids: [CENTER, NEIGHBOUR, REFERENCE, REF_NODE],
      label: "Graph",
      href: `/graph?center=${CENTER}&hops=1`,
    });
  });

  it("tapping another node changes the paper without closing the sheet", async () => {
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    act(() => adapter().tap(REFERENCE));
    const panel = await screen.findByRole("dialog", { name: /Deep Residual Learning/ });
    act(() => adapter().tap(NEIGHBOUR));
    await waitFor(() => expect(panel).toHaveTextContent("ImageNet Classification"));
    expect(panel).toHaveTextContent("Needs PDF");
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it("hands the adapter the band the open sheet covers, to keep the paper and the centre clear", async () => {
    // jsdom has no layout: the canvas is 1208 × 900, the floating sheet 380 px wide at its right.
    const boxes = (element: HTMLElement) =>
      element.dataset.testid === "graph-canvas"
        ? { offsetLeft: 0, offsetTop: 0, offsetWidth: 1208, offsetHeight: 900 }
        : element.getAttribute("role") === "dialog"
          ? { offsetLeft: 816, offsetTop: 12, offsetWidth: 380, offsetHeight: 620 }
          : null;
    const spies = (["offsetLeft", "offsetTop", "offsetWidth", "offsetHeight"] as const).map((property) =>
      vi.spyOn(HTMLElement.prototype, property, "get").mockImplementation(function (this: HTMLElement) {
        return boxes(this)?.[property] ?? 0;
      }),
    );
    try {
      renderAt(`/graph?center=${CENTER}`);
      await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
      expect(adapter().occlusions.at(-1)).toEqual({ insets: { top: 0, right: 0, bottom: 0, left: 0 }, reveal: [CENTER] });
      act(() => adapter().tap(REFERENCE));
      await screen.findByRole("dialog", { name: /Deep Residual Learning/ });
      await waitFor(() =>
        expect(adapter().occlusions.at(-1)).toEqual({
          insets: { top: 0, right: 1208 - 816 + 12, bottom: 0, left: 0 },
          reveal: [REFERENCE, CENTER],
        }),
      );
      act(() => adapter().tap(null));
      await waitFor(() =>
        expect(adapter().occlusions.at(-1)).toEqual({ insets: { top: 0, right: 0, bottom: 0, left: 0 }, reveal: [CENTER] }),
      );
    } finally {
      for (const spy of spies) spy.mockRestore();
    }
  });
});

describe("GraphPage — canvas", () => {
  it("restyles the canvas with the theme's palette and zooms from the zoom stack", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    expect(adapter().palettes.length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.click(screen.getByRole("button", { name: "Zoom out" }));
    await user.click(screen.getByRole("button", { name: "Fit to screen" }));
    expect(adapter().zooms).toEqual([1.25, 0.8]);
    expect(adapter().fits).toBe(1);
  });

  it("restyles the canvas when the theme changes, without a new layout", async () => {
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    const palettes = adapter().palettes.length;
    const layouts = adapter().layouts.length;
    try {
      act(() => getThemeStore().setPreference("dark"));
      await waitFor(() => expect(adapter().palettes.length).toBeGreaterThan(palettes));
      expect(adapter().layouts).toHaveLength(layouts);
    } finally {
      act(() => getThemeStore().setPreference("light"));
    }
  });

  it("counts nodes, edges, references and citing papers under the canvas", async () => {
    renderAt(`/graph?center=${CENTER}&hops=2`);
    expect(await screen.findByTestId("graph-stats")).toHaveTextContent(
      "4 nodes, 4 edges · 2 hops · 3 references, 0 cited by",
    );
  });

  it("walks the papers with the arrow keys by citations and opens one with Enter", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    const canvas = screen.getByRole("application", { name: /Citation graph, 4 papers/ });
    act(() => canvas.focus());
    await user.keyboard("{ArrowDown}");
    expect(adapter().focused.at(-1)).toBe(CENTER);
    await user.keyboard("{ArrowDown}");
    // Then the most cited: ImageNet (40) before Deep Residual Learning (12).
    expect(adapter().focused.at(-1)).toBe(NEIGHBOUR);
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("dialog", { name: /ImageNet Classification/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(adapter().focused.at(-1)).toBeNull();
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
          in_library: true,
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
      const panel = await screen.findByRole("dialog", { name: /Attention Is All You Need/ });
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

describe("GraphPage — highlight label", () => {
  /** The `dimmed` flags of the current adapter node elements, by node id. */
  function dimmedByNode(): Record<string, boolean> {
    const out: Record<string, boolean> = {};
    for (const el of adapter().elements) {
      if (el.data.kind === "node") out[String(el.data.id)] = el.data.dimmed === true;
    }
    return out;
  }

  async function pickHighlight(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Highlight" }));
    await user.click(await screen.findByRole("combobox", { name: "Highlight pool" }));
    await user.click(await screen.findByRole("option", { name: "Topics" }));
    await user.click(screen.getByRole("button", { name: "Highlight label" }));
    await user.click(await screen.findByRole("button", { name: /GNNs/ }));
  }

  it("dims the nodes without the highlighted label and keeps the others, in both layouts", async () => {
    const user = userEvent.setup();
    renderAt("/graph");
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    // No highlight yet: nothing dimmed.
    expect(Object.values(dimmedByNode())).toEqual([false, false, false, false]);

    await pickHighlight(user);
    await waitFor(() => expect(dimmedByNode()[CENTER]).toBe(false));
    expect(dimmedByNode()).toEqual({ [CENTER]: false, [REFERENCE]: true, [NEIGHBOUR]: false, [REF_NODE]: true });

    // Switching to the by-year layout keeps the highlight (it is element data, not layout state).
    await user.click(screen.getByRole("radio", { name: /By year/ }));
    await waitFor(() => expect(adapter().layouts.at(-1)?.layout).toBe("by-year"));
    expect(dimmedByNode()).toEqual({ [CENTER]: false, [REFERENCE]: true, [NEIGHBOUR]: false, [REF_NODE]: true });

    // And back to fcose.
    await user.click(screen.getByRole("radio", { name: /Force/ }));
    await waitFor(() => expect(adapter().layouts.at(-1)?.layout).toBe("fcose"));
    expect(dimmedByNode()).toEqual({ [CENTER]: false, [REFERENCE]: true, [NEIGHBOUR]: false, [REF_NODE]: true });
  });

  it("clearing the highlight from the controls restores full opacity", async () => {
    const user = userEvent.setup();
    renderAt(`/graph?center=${CENTER}`);
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await pickHighlight(user);
    await waitFor(() => expect(dimmedByNode()[REFERENCE]).toBe(true));
    // The capsule names the highlighted label.
    expect(screen.getByRole("button", { name: "Highlight: GNNs" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(Object.values(dimmedByNode())).toEqual([false, false, false, false]));
  });

  it("the existing edge-type filters still work while a label is highlighted", async () => {
    const user = userEvent.setup();
    renderAt("/graph");
    await waitFor(() => expect(adapter().elements.length).toBeGreaterThan(0));
    await pickHighlight(user);
    await waitFor(() => expect(dimmedByNode()[REFERENCE]).toBe(true));
    await user.keyboard("{Escape}");
    await openLegend(user);
    await user.click(screen.getByRole("switch", { name: /Uses method/ }));
    const edgeIds = adapter().elements.filter((el) => el.data.kind === "edge").map((el) => el.data.id);
    expect(edgeIds).toEqual([`${REFERENCE}->${NEIGHBOUR}`, `${CENTER}->${NEIGHBOUR}`, `${CENTER}->${REF_NODE}`]);
    // Node dimming is untouched by the edge filter.
    expect(dimmedByNode()[REFERENCE]).toBe(true);
  });
});
