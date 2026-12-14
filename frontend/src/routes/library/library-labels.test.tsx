/**
 * Library labels tests: a row's meta line names its labels (two, then "+N"; the filtered label
 * first and bold); the Label pill opens ONE searchable combobox over the whole label
 * vocabulary, each label with its library count — searching matches names and aliases — and
 * the choice is sent as `label_id` to `GET /api/v1/papers`, written to the URL, and shown
 * as a green removable pill; filtered by a label, the page is titled after it. Other params
 * (`status`, a legacy `pool`/`pool_id`, …) are ignored. The API client is mocked. The papers
 * are in the library (the list is library-only server-side).
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  makeLabel,
  TEST_USER,
} from "@/components/papers/test-mocks";
import {
  currentSearch,
  findList,
  findRow,
  findViewTitle,
  headerCount,
  lastListQuery,
  renderAt,
  serveCounts,
} from "@/routes/library/library-test-helpers";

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

const L_GNN = makeLabel({ id: "label-gnn", name: "GNNs", aliases: ["graph neural networks"] });
const L_TRANSFORMERS = makeLabel({ id: "label-transformers", name: "Transformers" });
const L_ECOLI = makeLabel({ id: "label-ecoli", name: "E. coli" });
const L_MINE = makeLabel({ id: "label-mine", name: "To read" });
const L_ARCHIVED = makeLabel({ id: "label-archived", name: "Archived label", merged_into: "label-gnn" });
const VOCABULARY = [L_GNN, L_TRANSFORMERS, L_ECOLI, L_MINE, L_ARCHIVED];

function labelledPaper(id: string, title: string, labels: Array<[string, string]>) {
  return {
    ...makeDetail({
      id,
      title,
      status: "ready",
      in_library: true,
      primary_type: { key: "method", name: "Method / tool / algorithm" },
    }),
    labels: labels.map(([labelId, name]) => ({
      label_id: labelId,
      name,
      source: "llm" as const,
      rejected: false,
    })),
  };
}

const GNN_PAPER = labelledPaper("p-gnn", "Graph Neural Networks for Cities", [
  [L_GNN.id, L_GNN.name],
  [L_TRANSFORMERS.id, L_TRANSFORMERS.name],
]);
const MULTI_PAPER = labelledPaper("p-multi", "Many Labels Paper", [
  [L_TRANSFORMERS.id, L_TRANSFORMERS.name],
  ["label-extra-1", "Extra one"],
  ["label-extra-2", "Extra two"],
  ["label-extra-3", "Extra three"],
]);
const ECOLI_PAPER = labelledPaper("p-ecoli", "E. coli Gene Regulation", [[L_ECOLI.id, L_ECOLI.name]]);
const PLAIN_PAPER = makeDetail({ id: "p-plain", title: "An Unlabelled Paper", status: "ready", in_library: true });

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [GNN_PAPER, MULTI_PAPER, ECOLI_PAPER, PLAIN_PAPER],
    labels: VOCABULARY,
  });
  serveCounts({
    all: 4,
    needs_pdf: 0,
    labels: { [L_GNN.id]: 1, [L_TRANSFORMERS.id]: 3, [L_ECOLI.id]: 1 },
  });
});

async function openLabelPicker(user: ReturnType<typeof userEvent.setup>) {
  await findList();
  await user.click(screen.getByRole("button", { name: "Label" }));
  return screen.findByRole("listbox", { name: "Labels" });
}

describe("LibraryPage — labels on the meta line", () => {
  it("names two labels, then +N", async () => {
    renderAt("/library");
    const gnn = within(await findRow("Graph Neural Networks for Cities")).getByTestId("label-chips");
    expect(within(gnn).getByText("GNNs")).toBeInTheDocument();
    expect(within(gnn).getByText("Transformers")).toBeInTheDocument();
    expect(gnn).not.toHaveTextContent("+");

    const multi = within(await findRow("Many Labels Paper")).getByTestId("label-chips");
    // 4 labels, 2 shown, "+2" for the rest (all four in the tooltip).
    expect(within(multi).getByText("+2")).toBeInTheDocument();
    expect(within(multi).getByText("Extra one")).toBeInTheDocument();
    expect(within(multi).queryByText("Extra three")).not.toBeInTheDocument();
    expect(multi).toHaveAttribute("title", "Transformers, Extra one, Extra two, Extra three");

    // No labels, no label segment.
    expect(within(await findRow("An Unlabelled Paper")).queryByTestId("label-chips")).not.toBeInTheDocument();
  });

  it("puts the filtered label first, in bold", async () => {
    renderAt(`/library?label_id=${L_TRANSFORMERS.id}`);
    const chips = within(await findRow("Graph Neural Networks for Cities")).getByTestId("label-chips");
    const names = within(chips).getAllByText(/GNNs|Transformers/);
    expect(names.map((name) => name.textContent)).toEqual(["Transformers", "GNNs"]);
    expect(names[0]).toHaveClass("font-semibold");
  });
});

describe("LibraryPage — the Label pill over the whole vocabulary", () => {
  it("lists every label of the vocabulary flat, with counts; merged labels excluded", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    const listbox = await openLabelPicker(user);
    await within(listbox).findByRole("option", { name: /GNNs/ });
    expect(within(listbox).getAllByRole("option")).toHaveLength(4);
    expect(within(listbox).getByRole("option", { name: /Transformers/ })).toHaveTextContent("3");
    expect(within(listbox).queryByText("Archived label")).not.toBeInTheDocument();
  });

  it("counts each label by its library papers", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    const listbox = await openLabelPicker(user);
    expect(await within(listbox).findByRole("option", { name: /Transformers/ })).toHaveTextContent("3");
  });

  it("searches by name and by alias, and picking a label sends label_id (no pool_id)", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library");
    const listbox = await openLabelPicker(user);
    await within(listbox).findByRole("option", { name: /GNNs/ });
    const search = screen.getByRole("combobox", { name: "Search labels" });
    await user.type(search, "graph neural");
    expect(within(listbox).getAllByRole("option")).toHaveLength(1);
    expect(within(listbox).getByRole("option", { name: /GNNs/ })).toHaveTextContent("aka graph neural networks");
    await user.click(within(listbox).getByRole("option", { name: /GNNs/ }));

    await waitFor(() => expect(lastListQuery().label_id).toBe(L_GNN.id));
    expect("pool_id" in lastListQuery()).toBe(false);
    expect(currentSearch(router)).toMatchObject({ label_id: L_GNN.id });
    expect("pool_id" in currentSearch(router)).toBe(false);
    expect("pool" in currentSearch(router)).toBe(false);
    expect(await screen.findByRole("button", { name: "Label: GNNs" })).toBeInTheDocument();
    expect(await findViewTitle("GNNs")).toBeInTheDocument();
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("1 paper"));
  });

  it("moves with the arrows and filters with Enter", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    const listbox = await openLabelPicker(user);
    await within(listbox).findByRole("option", { name: /GNNs/ });
    await user.click(screen.getByRole("combobox", { name: "Search labels" }));
    // Organisms: E. coli; Topics: GNNs, Transformers; My labels: To read.
    // The fake sorts by name: E. coli, GNNs, To read, Transformers — three down lands on Transformers.
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{Enter}");
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_TRANSFORMERS.id));
  });

  it("the pill's × removes the label filter", async () => {
    const user = userEvent.setup();
    const { router } = renderAt(`/library?label_id=${L_ECOLI.id}`);
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_ECOLI.id));
    const pill = await screen.findByRole("group", { name: "Label filter" });
    expect(await within(pill).findByRole("button", { name: "Label: E. coli" })).toBeInTheDocument();
    await user.click(within(pill).getByRole("button", { name: "Remove Label filter" }));
    await waitFor(() => expect(lastListQuery().label_id).toBeUndefined());
    expect(currentSearch(router).label_id).toBeUndefined();
  });
});

describe("LibraryPage — filter state in the URL", () => {
  it("initializes the filters from the search params and sends them to the API; other params are ignored", async () => {
    renderAt(`/library?label_id=${L_ECOLI.id}&type=method&status=failed&pool_id=pool-topics&pool=pool-topics&needs_pdf=true`);
    await waitFor(() => expect(lastListQuery().label_id).toBe(L_ECOLI.id));
    const query = lastListQuery();
    expect(query.type).toBe("method");
    expect(query.status).toBeUndefined();
    expect("pool_id" in query).toBe(false);
    expect(query.pdf_status).toBeUndefined();
    expect(await findRow("E. coli Gene Regulation")).toBeInTheDocument();
    expect(screen.queryByRole("listitem", { name: "Graph Neural Networks for Cities" })).not.toBeInTheDocument();
    // Titled after the label (a label view with another filter shows no preset count).
    expect(await findViewTitle("E. coli")).toBeInTheDocument();
  });

  it("titles a label view from the label's count", async () => {
    renderAt(`/library?label_id=${L_TRANSFORMERS.id}`);
    expect(await findViewTitle("Transformers")).toBeInTheDocument();
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("3 papers"));
  });
});
