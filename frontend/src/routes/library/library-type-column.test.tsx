/**
 * Library type tag / type filter / stale dot tests (planning T23; sprint 3 / T36; sprint 5 / U2):
 * each row ends with its type tag ("Method", or "Not classified"), with the amber stale dot when
 * the paper's cached detail marks an analysis output out of date (list rows carry no staleness,
 * and no detail is fetched per row); the Type pill sends the type key server-side, while "Not
 * classified" is filtered client-side (the API's `type` takes a key). The API client is mocked.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  mockApi,
  TEST_USER,
} from "@/components/papers/test-mocks";
import { queryKeys } from "@/lib/query-keys";
import {
  currentSearch,
  findList,
  findRow,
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

const METHOD = makeDetail({
  id: "method-1",
  title: "Attention Is All You Need",
  status: "ready",
  is_seed: true,
  primary_type: { key: "method", name: "Method / tool / algorithm" },
});
const REVIEW = makeDetail({
  id: "review-1",
  title: "A Survey of Graph Neural Networks",
  status: "ready",
  is_seed: true,
  primary_type: { key: "review", name: "Review / survey" },
});
const UNCLASSIFIED = makeDetail({
  id: "plain-1",
  title: "Some Unprocessed Stub",
  status: "queued",
  is_seed: true,
  primary_type: null,
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [METHOD, REVIEW, UNCLASSIFIED] });
  // Seeds, so the library's default view (F1) lists them.
  serveCounts({ all: 3, seeds: 3, explored: 0, needs_pdf: 0, labels: {} });
});

async function pickType(name: string) {
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /^Type/ }));
  const listbox = await screen.findByRole("listbox", { name: "Type" });
  await user.click(within(listbox).getByRole("option", { name }));
}

describe("LibraryPage — type tag", () => {
  it("ends each row with its type word, or Not classified", async () => {
    renderAt("/library");
    expect(within(await findRow("Attention Is All You Need")).getByText("Method")).toBeInTheDocument();
    expect(within(await findRow("A Survey of Graph Neural Networks")).getByText("Review")).toBeInTheDocument();
    expect(within(await findRow("Some Unprocessed Stub")).getByText("Not classified")).toBeInTheDocument();
  });

  it("adds the amber stale dot when the cached detail marks an output out of date", async () => {
    const { queryClient } = renderAt("/library");
    const methodRow = await findRow("Attention Is All You Need");
    expect(within(methodRow).queryByRole("img", { name: /out of date/ })).not.toBeInTheDocument();
    act(() => {
      queryClient.setQueryData(
        queryKeys.papers.detail("method-1"),
        makeDetail({
          id: "method-1",
          analysis_status: "stale",
          primary_type: { key: "method", name: "Method / tool / algorithm" },
        }),
      );
    });
    expect(await within(methodRow).findByRole("img", { name: "An analysis output is out of date" })).toBeInTheDocument();
    const reviewRow = await findRow("A Survey of Graph Neural Networks");
    expect(within(reviewRow).queryByRole("img", { name: /out of date/ })).not.toBeInTheDocument();
    // The stale dot never costs a request per row.
    expect(mockApi.GET.mock.calls.some(([path]) => path === "/api/v1/papers/{paper_id}")).toBe(false);
  });
});

describe("LibraryPage — Type pill", () => {
  it("sends the type server-side (type=review), in the URL, and the API filters the rows", async () => {
    const { router } = renderAt("/library");
    await findList();
    await pickType("Review / survey");
    await waitFor(() => expect(lastListQuery().type).toBe("review"));
    expect(currentSearch(router)).toMatchObject({ type: "review" });
    await waitFor(() =>
      expect(screen.queryByRole("listitem", { name: "Attention Is All You Need" })).not.toBeInTheDocument(),
    );
    expect(await findRow("A Survey of Graph Neural Networks")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Type: Review" })).toBeInTheDocument();
  });

  it('"Not classified" shows only papers without a type (client-side, no type sent)', async () => {
    renderAt("/library");
    await findList();
    await pickType("Not classified");
    await waitFor(() =>
      expect(screen.queryByRole("listitem", { name: "Attention Is All You Need" })).not.toBeInTheDocument(),
    );
    expect(await findRow("Some Unprocessed Stub")).toBeInTheDocument();
    expect(screen.queryByRole("listitem", { name: "A Survey of Graph Neural Networks" })).not.toBeInTheDocument();
    expect(lastListQuery().type).toBeUndefined();
    expect(screen.getByRole("button", { name: "Type: Not classified" })).toBeInTheDocument();
  });

  it("removing the Type pill shows every row again", async () => {
    const user = userEvent.setup();
    renderAt("/library?type=review");
    await findRow("A Survey of Graph Neural Networks");
    await user.click(screen.getByRole("button", { name: "Remove Type filter" }));
    expect(await findRow("Attention Is All You Need")).toBeInTheDocument();
    expect(await findRow("Some Unprocessed Stub")).toBeInTheDocument();
    expect(lastListQuery().type).toBeUndefined();
  });

  it("offers the default types and Not classified", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await findList();
    await user.click(screen.getByRole("button", { name: "Type" }));
    const listbox = await screen.findByRole("listbox", { name: "Type" });
    for (const name of [
      "Observation / new data",
      "Method / tool / algorithm",
      "Theory / framework",
      "Proof / formal result",
      "Review / survey",
      "Opinion / perspective",
      "Not classified",
    ]) {
      expect(within(listbox).getByRole("option", { name })).toBeInTheDocument();
    }
  });

  it("the type list moves with the arrows and picks with Enter", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await findList();
    await user.click(screen.getByRole("button", { name: "Type" }));
    const listbox = await screen.findByRole("listbox", { name: "Type" });
    await waitFor(() => expect(listbox).toHaveFocus());
    await user.keyboard("{ArrowDown}{Enter}");
    // The second option of the default taxonomy.
    await waitFor(() => expect(lastListQuery().type).toBeDefined());
    expect(screen.queryByRole("listbox", { name: "Type" })).not.toBeInTheDocument();
  });
});
