/**
 * Library page tests (sprint 5 / U2, the A5 reading list of slides 02 and 03): the rows (serif
 * title link, three authors + "+N", venue, year, the seed sprout), exceptions only, day headings,
 * the header's view title and count, the pills and the free-form filter in the URL and the API
 * query, infinite loading, the keyboard (↑/↓ skip headings, Enter / R / G), the empty and error
 * states, and the add-paper dialog. The API client is mocked (`@/lib/api`), the session comes
 * from a mocked `@/api/auth-api`. F1: `/library` lists the seeds; the tests that need every row
 * open `/library?seed=all`.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import {
  fail,
  installDomStubs,
  installFakeBackend,
  makeAuthor,
  makeDetail,
  makeLabel,
  makePool,
  mockApi,
  ok,
  TEST_USER,
} from "@/components/papers/test-mocks";
import { readPaperListContext } from "@/components/papers/paper-list-context";
import {
  currentSearch,
  findList,
  findRow,
  findViewTitle,
  headerCount,
  lastListQuery,
  listQueries,
  metaText,
  renderAt,
  serveCounts,
} from "@/routes/library/library-test-helpers";
import { resetLiveSubsteps } from "@/routes/library/use-live-substeps";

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

/** "Now" for the day headings: Monday 7 December 2026, 10:30 local time. */
const NOW = new Date(2026, 11, 7, 10, 30);
const at = (day: number, hour: number) => new Date(2026, 11, day, hour, 0).toISOString();

const SEED = makeDetail({
  id: "seed-1",
  title: "Attention Is All You Need",
  authors: ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar", "Jakob Uszkoreit", "Llion Jones"].map(
    (name) => makeAuthor(name),
  ),
  year: 2017,
  venue: "NeurIPS",
  status: "ready",
  pdf_status: "found",
  is_seed: true,
  min_depth: 0,
  created_at: at(7, 9),
});
const REFERENCE = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning",
  authors: [makeAuthor("Kaiming He")],
  year: 2016,
  venue: "CVPR",
  status: "needs_pdf",
  pdf_status: "not_found",
  is_seed: false,
  min_depth: 1,
  created_at: at(6, 18),
});
const ANALYZING = makeDetail({
  id: "live-1",
  title: "Graph Representation Learning with Transformers",
  year: 2012,
  status: "analyzing",
  pdf_status: "found",
  is_seed: false,
  min_depth: 1,
  created_at: at(5, 12),
});
const FAILED = makeDetail({
  id: "failed-1",
  title: "A Paper That Failed",
  year: 2008,
  status: "failed",
  pdf_status: "unknown",
  is_seed: false,
  min_depth: 2,
  created_at: at(5, 11),
});
const PAPERS = [SEED, REFERENCE, ANALYZING, FAILED];

/** F1: a label, its counts (12 papers, 3 of them seeds), and a paper carrying it. */
const POOL = makePool({ id: "pool-topics", name: "Topics" });
const TRANSFORMERS = makeLabel({ id: "label-transformers", pool_id: POOL.id, name: "Transformers" });
const COUNTS_WITH_LABEL = {
  all: 452,
  seeds: 41,
  explored: 411,
  needs_pdf: 37,
  labels: { [TRANSFORMERS.id]: 12 },
  label_seeds: { [TRANSFORMERS.id]: 3 },
};
function withLabel(paper: ReturnType<typeof makeDetail>) {
  return {
    ...paper,
    labels: [
      {
        pool_id: POOL.id,
        pool_name: POOL.name,
        labels: [
          { label_id: TRANSFORMERS.id, name: TRANSFORMERS.name, pool_id: POOL.id, source: "llm" as const, rejected: false },
        ],
      },
    ],
  };
}
function installLabelled(labelled: ReturnType<typeof makeDetail>) {
  installFakeBackend({
    papers: PAPERS.map((paper) => (paper.id === labelled.id ? withLabel(paper) : paper)),
    pools: [POOL],
    poolLabels: [TRANSFORMERS],
  });
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  resetLiveSubsteps();
  window.sessionStorage.clear();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: PAPERS });
  serveCounts({ all: 452, seeds: 41, explored: 411, needs_pdf: 37, labels: {} });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("LibraryPage — reading list", () => {
  it("renders each paper as a serif title link and one meta line (three authors + N, venue, year)", async () => {
    renderAt("/library?seed=all");
    const row = await findRow("Attention Is All You Need");
    expect(within(row).getByRole("link", { name: "Attention Is All You Need" })).toHaveAttribute(
      "href",
      "/papers/seed-1",
    );
    const meta = metaText(row);
    expect(meta).toContain("Ashish Vaswani, Noam Shazeer, Niki Parmar +2");
    expect(meta).toContain("NeurIPS");
    expect(meta).toContain("2017");
    // A seed carries the sprout and the word; an explored paper says nothing about its origin.
    expect(meta).toContain("Seed");
    expect(metaText(await findRow("Deep Residual Learning"))).not.toContain("Seed");
    expect(metaText(await findRow("Deep Residual Learning"))).not.toMatch(/depth/);
  });

  it("shows status, PDF and origin only when unusual", async () => {
    renderAt("/library?seed=all");
    // A ready paper with a PDF shows its type and nothing else.
    const ready = await findRow("Attention Is All You Need");
    expect(ready.querySelector("[data-exception]")).toBeNull();
    expect(within(await findRow("Deep Residual Learning")).getByText("Needs PDF")).toBeInTheDocument();
    expect(within(await findRow("A Paper That Failed")).getByText("Failed")).toBeInTheDocument();
    expect(
      within(await findRow("Graph Representation Learning with Transformers")).getByText("Analyzing"),
    ).toBeInTheDocument();
    expect(ready).toHaveAttribute("data-status", "ready");
  });

  it("groups the rows by day added, with each day's count", async () => {
    renderAt("/library?seed=all");
    const list = await findList();
    const headings = within(list).getAllByRole("heading").map((heading) => heading.textContent);
    expect(headings).toEqual(["Today", "Yesterday", "Saturday 5 December"]);
    expect(within(list).getByText("2 papers")).toBeInTheDocument();
    expect(within(list).getAllByText("1 paper")).toHaveLength(2);
  });

  it("offers Read (with a PDF) and Graph on each row", async () => {
    renderAt("/library?seed=all");
    const row = await findRow("Attention Is All You Need");
    expect(within(row).getByRole("link", { name: "Read Attention Is All You Need" })).toHaveAttribute(
      "href",
      "/papers/seed-1/read",
    );
    expect(
      within(row).getByRole("link", { name: "Graph of Attention Is All You Need" }).getAttribute("href"),
    ).toMatch(/^\/graph\?center=seed-1&hops=1$/);
    // No PDF, no Read.
    const noPdf = await findRow("Deep Residual Learning");
    expect(within(noPdf).queryByRole("link", { name: /^Read / })).not.toBeInTheDocument();
    expect(within(noPdf).getByRole("link", { name: /^Graph of / })).toBeInTheDocument();
  });

  it("fetches the next page as the window nears the end", async () => {
    const many = Array.from({ length: 60 }, (_, index) =>
      makeDetail({ id: `p-${index}`, title: `Paper number ${index}`, created_at: at(7, 9) }),
    );
    installFakeBackend({ papers: many });
    serveCounts({ all: 60, seeds: 0, explored: 60, needs_pdf: 0, labels: {} });
    const height = window.innerHeight;
    Object.defineProperty(window, "innerHeight", { configurable: true, value: 4000 });
    try {
      renderAt("/library?seed=all");
      await findRow("Paper number 0");
      await waitFor(() => expect(lastListQuery().cursor).toBe("50"));
      expect(await findRow("Paper number 59")).toBeInTheDocument();
      // The whole day is known once the last page is in.
      expect(within(await findList()).getByText("60 papers")).toBeInTheDocument();
    } finally {
      Object.defineProperty(window, "innerHeight", { configurable: true, value: height });
    }
  });
});

describe("LibraryPage — keyboard", () => {
  it("moves with the arrows across day headings and opens the paper with Enter", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library?seed=all");
    const first = await findRow("Attention Is All You Need");
    expect(first).toHaveAttribute("tabindex", "0");
    first.focus();
    await user.keyboard("{ArrowDown}");
    expect(await findRow("Deep Residual Learning")).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(await findRow("Graph Representation Learning with Transformers")).toHaveFocus();
    await user.keyboard("{ArrowUp}{ArrowUp}{ArrowUp}");
    expect(first).toHaveFocus();
    await user.keyboard("{End}");
    expect(await findRow("A Paper That Failed")).toHaveFocus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/failed-1"));
  });

  it("R reads the focused paper, G opens its graph", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library?seed=all");
    (await findRow("Attention Is All You Need")).focus();
    await user.keyboard("r");
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/seed-1/read"));

    await act(() => router.navigate({ to: "/library", search: { seed: "all" } }));
    (await findRow("Deep Residual Learning")).focus();
    // No PDF: R does nothing.
    await user.keyboard("r");
    expect(router.state.location.pathname).toBe("/library");
    await user.keyboard("g");
    await waitFor(() => expect(router.state.location.pathname).toBe("/graph"));
    expect(currentSearch(router)).toMatchObject({ center: "ref-1", hops: 1 });
  });
});

describe("LibraryPage — the list the paper page steps through (J / K, back link)", () => {
  it("opening a row records the loaded rows in display order, the view's title and URL", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library?seed=all");
    const row = await findRow("Deep Residual Learning");
    await user.click(within(row).getByRole("link", { name: "Deep Residual Learning" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/ref-1"));
    expect(readPaperListContext()).toEqual({
      ids: ["seed-1", "ref-1", "live-1", "failed-1"],
      label: "All papers",
      href: "/library?seed=all",
    });

    // J steps to the next row of the list; the back link returns to it.
    await screen.findByRole("heading", { level: 1, name: "Deep Residual Learning" });
    await user.keyboard("j");
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/live-1"));
    const back = await within(screen.getByRole("main")).findByRole("link", { name: "All papers" });
    expect(back).toHaveAttribute("href", "/library?seed=all");
  });

  it("Enter in the default view records that view (Seeds, at /library)", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library");
    (await findRow("Attention Is All You Need")).focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/seed-1"));
    expect(readPaperListContext()).toEqual({ ids: ["seed-1"], label: "Seeds", href: "/library" });
  });

  it("a label view records the label's name", async () => {
    installLabelled(SEED);
    serveCounts(COUNTS_WITH_LABEL);
    const user = userEvent.setup();
    const { router } = renderAt(`/library?label_id=${TRANSFORMERS.id}`);
    (await findRow("Attention Is All You Need")).focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/seed-1"));
    expect(readPaperListContext()?.label).toBe("Transformers");
  });

  it("clicks that do not open a paper record nothing", async () => {
    const user = userEvent.setup();
    renderAt("/library?seed=all");
    const row = await findRow("Deep Residual Learning");
    await user.click(within(row).getByRole("link", { name: /^Graph of / }));
    expect(readPaperListContext()).toBeNull();
  });
});

describe("LibraryPage — header", () => {
  it("the default view is the seeds: title, count and note from the counts API", async () => {
    renderAt("/library");
    expect(await findViewTitle("Seeds")).toBeInTheDocument();
    // The page's own heading names the place, for assistive technology.
    expect(screen.getByRole("heading", { level: 1, name: "Library" })).toBeInTheDocument();
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("41 papers · added by you"));
    expect(lastListQuery().is_seed).toBe(true);
    // Only the seed is listed, without the Seed mark (every row is one).
    const row = await findRow("Attention Is All You Need");
    expect(metaText(row)).not.toContain("Seed");
    expect(screen.queryByRole("listitem", { name: "Deep Residual Learning" })).not.toBeInTheDocument();
  });

  it("All papers: title and count", async () => {
    renderAt("/library?seed=all");
    expect(await findViewTitle("All papers")).toBeInTheDocument();
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("452 papers"));
    expect(lastListQuery().is_seed).toBeUndefined();
  });

  it("rewrites the legacy seed=seed to /library (the same view)", async () => {
    const { router } = renderAt("/library?seed=seed&type=method");
    await waitFor(() => expect(currentSearch(router)).toEqual({ type: "method" }));
    expect(await findViewTitle("Seeds")).toBeInTheDocument();
    expect(lastListQuery()).toMatchObject({ is_seed: true, type: "method" });
  });

  it("a label view counts the label's papers of the origin", async () => {
    installLabelled(SEED);
    serveCounts(COUNTS_WITH_LABEL);
    const { router } = renderAt(`/library?label_id=${TRANSFORMERS.id}`);
    expect(await findViewTitle("Transformers")).toBeInTheDocument();
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("3 seeds"));
    await act(() => router.navigate({ to: "/library", search: { label_id: TRANSFORMERS.id, seed: "all" } }));
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("12 papers"));
    await act(() => router.navigate({ to: "/library", search: { label_id: TRANSFORMERS.id, seed: "explored" } }));
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("9 explored papers"));
  });

  it("shows the filtered total once every page is loaded when no preset count applies", async () => {
    renderAt("/library?seed=explored&year_from=2016");
    expect(await findViewTitle("Explored")).toBeInTheDocument();
    await findRow("Deep Residual Learning");
    // Explored papers from 2016 on: only Deep Residual Learning has a year in range.
    await waitFor(async () => expect(await headerCount()).toHaveTextContent("1 paper · found in references"));
  });
});

describe("LibraryPage — filters", () => {
  it("the removed controls are gone (no Status select, Needs-PDF / unexplored checkboxes, Pool select)", async () => {
    renderAt("/library");
    await findList();
    expect(screen.queryByLabelText("Status")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Needs PDF only")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Show unexplored references")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Pool")).not.toBeInTheDocument();
    const filters = screen.getByRole("group", { name: "Filters" });
    for (const pill of ["Type", "Label", "Origin: Seeds", "Year"]) {
      expect(within(filters).getByRole("button", { name: pill })).toBeInTheDocument();
    }
  });

  it("the Origin pill shows Seeds by default (no ×), widens to Explored or All, and its × returns to Seeds", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library");
    await findList();
    const origin = () => screen.getByRole("group", { name: "Origin filter" });
    expect(within(origin()).getByRole("button", { name: "Origin: Seeds" })).toBeInTheDocument();
    expect(within(origin()).queryByRole("button", { name: "Remove Origin filter" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Origin: Seeds" }));
    const listbox = await screen.findByRole("listbox", { name: "Origin" });
    expect(within(listbox).getAllByRole("option").map((option) => option.textContent)).toEqual([
      expect.stringContaining("Seeds"),
      expect.stringContaining("Explored"),
      expect.stringContaining("All papers"),
    ]);
    await user.click(within(listbox).getByRole("option", { name: /Explored/ }));
    await waitFor(() => expect(lastListQuery().is_seed).toBe(false));
    expect(currentSearch(router)).toMatchObject({ seed: "explored" });
    expect(within(origin()).getByRole("button", { name: "Origin: Explored" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Origin: Explored" }));
    await user.click(within(await screen.findByRole("listbox", { name: "Origin" })).getByRole("option", { name: /All papers/ }));
    await waitFor(() => expect(lastListQuery().is_seed).toBeUndefined());
    expect(currentSearch(router)).toMatchObject({ seed: "all" });
    expect(await findRow("Deep Residual Learning")).toBeInTheDocument();

    await user.click(within(origin()).getByRole("button", { name: "Remove Origin filter" }));
    await waitFor(() => expect(lastListQuery().is_seed).toBe(true));
    expect(currentSearch(router).seed).toBeUndefined();
    expect(within(origin()).getByRole("button", { name: "Origin: Seeds" })).toBeInTheDocument();
  });

  it("the Year pill applies a range (numbers in the URL) and refuses a partial year", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library");
    await findList();
    await user.click(screen.getByRole("button", { name: "Year" }));
    const form = await screen.findByRole("form", { name: "Year range" });
    const from = within(form).getByLabelText("From");
    await user.type(from, "20");
    expect(within(form).getByRole("button", { name: "Apply" })).toBeDisabled();
    await user.type(from, "16");
    await user.type(within(form).getByLabelText("To"), "2017");
    await user.click(within(form).getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(lastListQuery()).toMatchObject({ year_from: 2016, year_to: 2017 }));
    expect(currentSearch(router)).toMatchObject({ year_from: 2016, year_to: 2017 });
    expect(screen.getByRole("button", { name: "Year: 2016–2017" })).toBeInTheDocument();
  });

  it("debounces the free-form filter into q and keeps it in the URL", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library");
    await findList();
    const before = listQueries().length;
    await user.type(screen.getByRole("searchbox", { name: "Library search" }), "attention");
    // One request for the whole word, after the pause — not one per keystroke.
    await waitFor(() => expect(lastListQuery().q).toBe("attention"));
    expect(listQueries().length).toBe(before + 1);
    expect(currentSearch(router)).toMatchObject({ q: "attention" });
    expect(await findRow("Attention Is All You Need")).toBeInTheDocument();
  });

  it("reads the filters from the URL and follows a URL change made elsewhere", async () => {
    const { router } = renderAt("/library?q=residual&seed=all&status=failed&pool_id=x");
    await waitFor(() => expect(lastListQuery().q).toBe("residual"));
    expect(lastListQuery().status).toBeUndefined();
    expect(lastListQuery().pool_id).toBeUndefined();
    expect(lastListQuery().is_seed).toBeUndefined();
    const field = screen.getByRole("searchbox", { name: "Library search" });
    expect(field).toHaveValue("residual");
    await act(() => router.navigate({ to: "/library", search: { seed: "explored" } }));
    await waitFor(() => expect(field).toHaveValue(""));
    expect(lastListQuery()).toMatchObject({ is_seed: false });
  });

  it("the sort menu offers the five orders, each with its description", async () => {
    const user = userEvent.setup();
    renderAt("/library");
    await findList();
    await user.click(screen.getByRole("button", { name: "Sort: Recently added" }));
    const options = await screen.findAllByRole("menuitemradio");
    expect(options.map((option) => option.textContent)).toEqual([
      "Recently addedNewest first, grouped by day added",
      "Year (newest first)Latest first, grouped by year",
      "Year (oldest first)Earliest first, grouped by year",
      "Title (A–Z)Alphabetical, grouped by letter",
      "First author (A–Z)By family name, then title",
    ]);
    expect(screen.getByRole("menuitemradio", { name: /Recently added/ })).toHaveAttribute("aria-checked", "true");
  });
});

describe("LibraryPage — sort (S1)", () => {
  it("a sort goes to the URL as a new history entry and to the API; the rows group by letter", async () => {
    // The API sorts: serve the rows in title order.
    installFakeBackend({ papers: [FAILED, SEED, REFERENCE, ANALYZING] });
    const user = userEvent.setup();
    const { router } = renderAt("/library?seed=all");
    await findRow("Attention Is All You Need");
    expect(lastListQuery().sort).toBeUndefined();

    await user.click(screen.getByRole("button", { name: "Sort: Recently added" }));
    await user.click(await screen.findByRole("menuitemradio", { name: /Title \(A–Z\)/ }));
    await waitFor(() => expect(lastListQuery().sort).toBe("title"));
    expect(currentSearch(router)).toMatchObject({ seed: "all", sort: "title" });
    expect(screen.getByRole("button", { name: "Sort: Title (A–Z)" })).toBeInTheDocument();
    const list = await findList();
    await waitFor(() =>
      expect(within(list).getAllByRole("heading").map((heading) => heading.textContent)).toEqual(["A", "D", "G"]),
    );
    expect(within(list).getByText("2 papers")).toBeInTheDocument();

    // J / K follow the displayed order.
    const row = await findRow("Deep Residual Learning");
    await user.click(within(row).getByRole("link", { name: "Deep Residual Learning" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/ref-1"));
    expect(readPaperListContext()).toMatchObject({
      ids: ["failed-1", "seed-1", "ref-1", "live-1"],
      href: "/library?seed=all&sort=title",
    });

    // Back to the list, then Back again: the order before the sort (it pushed an entry).
    act(() => router.history.back());
    await waitFor(() => expect(currentSearch(router)).toMatchObject({ sort: "title" }));
    act(() => router.history.back());
    await waitFor(() => expect(currentSearch(router).sort).toBeUndefined());
    await waitFor(() => expect(lastListQuery().sort).toBeUndefined());
  });

  it("reads the sort from the URL and groups the year orders by year", async () => {
    installFakeBackend({ papers: [SEED, REFERENCE, { ...ANALYZING, year: null }, FAILED] });
    renderAt("/library?seed=all&sort=year_desc");
    const list = await findList();
    expect(lastListQuery()).toMatchObject({ sort: "year_desc" });
    expect(screen.getByRole("button", { name: "Sort: Year (newest first)" })).toBeInTheDocument();
    await waitFor(() =>
      expect(within(list).getAllByRole("heading").map((heading) => heading.textContent)).toEqual([
        "2017",
        "2016",
        "No year",
        "2008",
      ]),
    );
  });

  it("groups the first-author order by the family name's initial; an unknown sort reads as the default", async () => {
    installFakeBackend({
      papers: [
        { ...REFERENCE, authors: [makeAuthor("Kaiming He")] },
        { ...SEED, authors: [makeAuthor("Vaswani, Ashish")] },
        { ...ANALYZING, authors: [] },
      ],
    });
    const { router } = renderAt("/library?seed=all&sort=author");
    const list = await findList();
    expect(lastListQuery()).toMatchObject({ sort: "author" });
    await waitFor(() =>
      expect(within(list).getAllByRole("heading").map((heading) => heading.textContent)).toEqual([
        "H",
        "V",
        "No author",
      ]),
    );
    await act(() => router.navigate({ to: "/library", search: { seed: "all", sort: "citations" } }));
    await waitFor(() => expect(lastListQuery().sort).toBeUndefined());
    expect(screen.getByRole("button", { name: "Sort: Recently added" })).toBeInTheDocument();
  });
});

describe("LibraryPage — empty and error states", () => {
  it("no match: says so and clears the filters", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library?q=zeppelin&seed=all");
    expect(await screen.findByText("No papers match these filters.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    await findRow("Attention Is All You Need");
    expect(currentSearch(router)).toEqual({});
    expect(screen.getByRole("searchbox", { name: "Library search" })).toHaveValue("");
  });

  it("no seed matches the free-form filter: offers all the papers that match", async () => {
    const user = userEvent.setup();
    const { router } = renderAt("/library?q=residual");
    expect(await screen.findByText("No seeds match these filters.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show all papers that match" }));
    expect(await findRow("Deep Residual Learning")).toBeInTheDocument();
    expect(currentSearch(router)).toEqual({ q: "residual", seed: "all" });
  });

  it("a label no seed carries: says so and offers all the papers with the label", async () => {
    installLabelled(REFERENCE);
    serveCounts({ ...COUNTS_WITH_LABEL, labels: { [TRANSFORMERS.id]: 1 }, label_seeds: { [TRANSFORMERS.id]: 0 } });
    const user = userEvent.setup();
    const { router } = renderAt(`/library?label_id=${TRANSFORMERS.id}`);
    expect(await screen.findByText("No seed carries this label.")).toBeInTheDocument();
    expect(screen.getByText("1 paper found in references carries it.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show all papers with this label" }));
    expect(await findRow("Deep Residual Learning")).toBeInTheDocument();
    expect(currentSearch(router)).toEqual({ label_id: TRANSFORMERS.id, seed: "all" });
  });

  it("an empty library invites the first paper with the one Add paper dialog", async () => {
    installFakeBackend({ papers: [] });
    serveCounts({ all: 0, seeds: 0, explored: 0, needs_pdf: 0, labels: {} });
    const user = userEvent.setup();
    renderAt("/library");
    expect(await screen.findByText("No papers yet.")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Add paper" })).toHaveLength(1);
    // Nothing to filter yet: no filter row.
    expect(screen.queryByLabelText("Library search")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add your first paper" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("a failed load offers to try again", async () => {
    mockApi.GET.mockImplementation((path: string) =>
      Promise.resolve(path === "/api/v1/papers" ? fail(500, "database unavailable") : ok({})),
    );
    renderAt("/library");
    expect(await screen.findByText("The library could not be loaded.")).toBeInTheDocument();
    expect(screen.getByText("database unavailable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("LibraryPage — add paper dialog", () => {
  it("shows 'Added to your library' with a link for a new paper", async () => {
    mockApi.POST.mockImplementation((path: string) => {
      if (path === "/api/v1/papers") return Promise.resolve(ok({ created: true, paper: SEED }));
      return Promise.resolve(ok({}));
    });
    renderAt("/library");
    await findRow("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await user.type(await screen.findByLabelText("Identifier or URL"), "10.48550/arXiv.1706.03762");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add paper" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers", {
        body: { identifier: "10.48550/arXiv.1706.03762" },
      }),
    );
    expect(await screen.findByText("Added to your library")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /Open Attention Is All You Need/ });
    expect(link).toHaveAttribute("href", "/papers/seed-1");
  });

  it("shows 'Already in your library' when the paper exists", async () => {
    mockApi.POST.mockImplementation((path: string) => {
      if (path === "/api/v1/papers") return Promise.resolve(ok({ created: false, paper: REFERENCE }));
      return Promise.resolve(ok({}));
    });
    renderAt("/library");
    await findRow("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await user.type(await screen.findByLabelText("Identifier or URL"), "10.1109/cvpr.2016.90");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add paper" }));
    expect(await screen.findByText("Already in your library")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open Deep Residual Learning/ })).toHaveAttribute(
      "href",
      "/papers/ref-1",
    );
  });

  it("shows the API error when adding fails", async () => {
    mockApi.POST.mockResolvedValue({
      data: undefined,
      error: { detail: "could not resolve identifier" },
      response: new Response(JSON.stringify({ detail: "could not resolve identifier" }), {
        status: 422,
      }),
    });
    renderAt("/library");
    await findRow("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await user.type(await screen.findByLabelText("Identifier or URL"), "not-an-id");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add paper" }));
    expect(await screen.findByText(/could not resolve identifier/)).toBeInTheDocument();
  });

  it("keeps the submit button disabled while the identifier is empty", async () => {
    renderAt("/library");
    await findRow("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    const dialog = await screen.findByRole("dialog");
    const submit = within(dialog).getByRole("button", { name: "Add paper" });
    expect(submit).toBeDisabled();
  });
});
