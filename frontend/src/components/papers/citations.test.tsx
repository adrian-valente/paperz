/**
 * The References / Cited-by panel (`CitationsPanel`, slide 05): unresolved references shown as
 * written (italic title, "unresolved" tag, Open link or Search Scholar, Show raw), linked
 * references (in library / not in library, linked to their page), the citation-type segments with
 * Unresolved, the first ten rows then "Show all N" (windowed), sorting (by first author, for
 * linked and unresolved rows alike), the list recorded for J / K when a paper is opened, and the
 * loading / empty states.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { CitationsPanel, INITIAL_CITATION_ROWS } from "@/components/papers/citations";
import { readPaperListContext } from "@/components/papers/paper-list-context";
import { installDomStubs, installFakeBackend, makeDetail, mockApi } from "@/components/papers/test-mocks";
import { renderInRouter } from "@/components/papers/test-router";
import type { CitationEdge, PaperDetail } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  window.sessionStorage.clear();
});

const UNRESOLVED_TOOLTIP =
  "Not found in Semantic Scholar or Crossref; shown as written in this paper's reference list";

const CITING = makeDetail({ id: "paper-1", title: "The citing paper" });
const CITED = makeDetail({
  id: "cited-1",
  title: "Deep Residual Learning",
  year: 2016,
  in_library: true,
  authors: [
    { id: "h1", name: "Kaiming He" },
    { id: "h2", name: "Xiangyu Zhang" },
  ],
});
const STUB = makeDetail({ id: "stub-1", title: "A Reference Paper", year: 2020, status: "unprocessed", in_library: false });

const CLIP_RAW =
  "Alec Radford, Jong Wook Kim, Ilya Sutskever. " +
  "Learning transferable visual models from natural language supervision. (2021). " +
  "International Conference on Machine Learning (ICML)";
const CLIP_TITLE = "Learning transferable visual models from natural language supervision";

const BACKGROUND = { key: "background", confidence: 0.8, source: "llm" as const };
const USES_DATA = { key: "uses_data", confidence: 0.8, source: "llm" as const };

function renderPanel(paper: PaperDetail = CITING, direction: "out" | "in" = "out") {
  return renderInRouter(<CitationsPanel paper={paper} direction={direction} />);
}

async function waitForRows() {
  await waitFor(() => expect(screen.getAllByRole("listitem").length).toBeGreaterThan(0));
}

describe("CitationsPanel — unresolved references as written", () => {
  it("shows the title in italics with the unresolved tag, Open link, the meta line and Show raw", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [
        [
          "paper-1",
          null,
          {
            raw_reference: CLIP_RAW,
            raw_title: CLIP_TITLE,
            raw_year: 2021,
            raw_authors: "A. Radford, J. W. Kim et al.",
            raw_venue: "International Conference on Machine Learning (ICML)",
            raw_url: "https://openreview.net/forum?id=abc123",
          },
        ],
      ],
    });
    await renderPanel();
    await waitForRows();

    const title = screen.getByText(CLIP_TITLE);
    expect(title.closest("a")).toBeNull();
    expect(title.className).toContain("italic");
    expect(screen.getByText("unresolved")).toHaveAttribute("title", UNRESOLVED_TOOLTIP);

    const link = screen.getByRole("link", { name: "Open link" });
    expect(link).toHaveAttribute("href", "https://openreview.net/forum?id=abc123");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");

    expect(
      screen.getByText("A. Radford, J. W. Kim et al. · 2021 · International Conference on Machine Learning (ICML)"),
    ).toBeInTheDocument();

    expect(screen.queryByText(CLIP_RAW)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show raw" }));
    expect(await screen.findByTestId("raw-reference")).toHaveTextContent(CLIP_RAW);
  });

  it("falls back to a Google Scholar title search when the reference has no URL", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [["paper-1", null, { raw_reference: CLIP_RAW, raw_title: CLIP_TITLE, raw_url: null }]],
    });
    await renderPanel();
    await waitForRows();
    expect(screen.getByRole("link", { name: "Search Scholar" })).toHaveAttribute(
      "href",
      `https://scholar.google.com/scholar?q=${encodeURIComponent(CLIP_TITLE)}`,
    );
  });

  it("shows the raw text as the title when the edge has nothing better, never 'Unresolved reference'", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [["paper-1", null, { raw_reference: "Doe J. Journal of Examples 42, 2019.", raw_title: null }]],
    });
    await renderPanel();
    await waitForRows();
    expect(screen.getByText("Doe J. Journal of Examples 42, 2019.")).toBeInTheDocument();
    expect(screen.queryByText("Unresolved reference")).not.toBeInTheDocument();
  });

  it("prefers the server-side display_title", async () => {
    installFakeBackend({
      papers: [CITING],
      citations: [["paper-1", null, { display_title: "Attention Is All You Need", raw_title: null, raw_reference: "[12] Vaswani et al." }]],
    });
    await renderPanel();
    await waitForRows();
    expect(screen.getByText("Attention Is All You Need")).toBeInTheDocument();
  });
});

describe("CitationsPanel — linked references", () => {
  it("links papers to their page, marking the ones already in the library", async () => {
    installFakeBackend({
      papers: [CITING, CITED, STUB],
      citations: [
        ["paper-1", "cited-1", { kind: "library", raw_reference: null, types: [BACKGROUND] }],
        ["paper-1", "stub-1", { kind: "stub", raw_reference: null }],
      ],
    });
    await renderPanel();
    await waitForRows();
    const [first, second] = screen.getAllByRole("listitem");
    expect(within(first!).getByRole("link", { name: "Deep Residual Learning" })).toHaveAttribute("href", "/papers/cited-1");
    expect(first).toHaveTextContent("Kaiming He et al.·2016·In library");
    expect(within(first!).getByRole("button", { name: /Citation type: Background/ })).toBeInTheDocument();
    expect(within(second!).getByRole("link", { name: "A Reference Paper" })).toHaveAttribute("href", "/papers/stub-1");
    expect(second).toHaveTextContent("Reference");
  });

  it("records the list for J / K when a paper is opened from it", async () => {
    installFakeBackend({
      papers: [CITING, CITED, STUB],
      citations: [
        ["paper-1", "cited-1", { kind: "library", raw_reference: null }],
        ["paper-1", null, { raw_title: "Unlinked", raw_reference: "Unlinked." }],
        ["paper-1", "stub-1", { kind: "stub", raw_reference: null }],
      ],
    });
    await renderPanel();
    await waitForRows();
    await userEvent.click(screen.getByRole("link", { name: "Deep Residual Learning" }));
    expect(readPaperListContext()).toEqual({
      ids: ["cited-1", "stub-1"],
      label: "The citing paper",
      href: "/papers/paper-1",
    });
  });
});

describe("CitationsPanel — segments, Show all, sort", () => {
  function manyEdges(count: number): Array<[string, string | null, Partial<CitationEdge>?]> {
    return Array.from({ length: count }, (_, index) => [
      "paper-1",
      null,
      {
        raw_title: `Reference ${String(index + 1).padStart(2, "0")}`,
        raw_reference: `Reference ${index + 1}.`,
        raw_year: 2000 + index,
        types: [index % 3 === 0 ? USES_DATA : BACKGROUND],
      },
    ]);
  }

  it("filters by citation type and Unresolved, with the counts of reference_counts", async () => {
    installFakeBackend({
      papers: [CITING, CITED],
      citations: [
        ["paper-1", "cited-1", { kind: "library", raw_reference: null, types: [USES_DATA] }],
        ["paper-1", null, { raw_title: "Unlinked A", raw_reference: "A.", types: [BACKGROUND] }],
        ["paper-1", null, { raw_title: "Unlinked B", raw_reference: "B.", types: [BACKGROUND] }],
      ],
    });
    const paper: PaperDetail = {
      ...CITING,
      reference_counts: { total: 3, linked: 1, in_library: 1, unresolved: 2, by_type: { background: 2, uses_data: 1 } },
    };
    await renderPanel(paper);
    await waitForRows();
    const segments = screen.getByRole("radiogroup", { name: "Citation type" });
    // Default types first in design order (uses data before background), Unresolved last.
    expect(within(segments).getAllByRole("radio").map((radio) => radio.textContent)).toEqual([
      "All 3",
      "Uses data 1",
      "Background 2",
      "Unresolved 2",
    ]);
    await userEvent.click(within(segments).getByRole("radio", { name: /Uses data/ }));
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Deep Residual Learning" })).toBeInTheDocument();
    await userEvent.click(within(segments).getByRole("radio", { name: /Unresolved/ }));
    expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      expect.stringContaining("Unlinked A"),
      expect.stringContaining("Unlinked B"),
    ]);
  });

  it("shows the first rows, then Show all N as a windowed list", async () => {
    installFakeBackend({ papers: [CITING], citations: manyEdges(14) });
    await renderPanel();
    await waitForRows();
    expect(screen.getAllByRole("listitem")).toHaveLength(INITIAL_CITATION_ROWS);
    await userEvent.click(screen.getByRole("button", { name: "Show all 14" }));
    const list = screen.getByRole("list", { name: "References" });
    // Fixed 56 px rows, absolutely placed: the list reserves the height of all of them.
    expect(list.style.height).toBe(`${14 * 56}px`);
    expect(within(list).getAllByRole("listitem").length).toBeGreaterThan(INITIAL_CITATION_ROWS);
    expect(screen.queryByRole("button", { name: /Show all/ })).not.toBeInTheDocument();
  });

  it("sorts by year, newest first", async () => {
    installFakeBackend({ papers: [CITING], citations: manyEdges(3) });
    await renderPanel();
    await waitForRows();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Sort the list" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "Year, newest first" }));
    await waitFor(() =>
      expect(screen.getAllByRole("listitem")[0]).toHaveTextContent("Reference 03"),
    );
  });
});

describe("CitationsPanel — sort by first author", () => {
  const titles = () =>
    screen.getAllByRole("listitem").map((item) => within(item).getAllByText(/./)[0]?.textContent ?? "");

  async function sortByAuthor(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Sort the list" }));
    await user.click(await screen.findByRole("menuitemradio", { name: "First author (A–Z)" }));
  }

  it("orders linked rows by their first author's family name, unresolved ones by the first name written; no author last", async () => {
    installFakeBackend({
      papers: [CITING, CITED, STUB],
      citations: [
        ["paper-1", null, { raw_title: "Whisper", raw_reference: "W.", raw_authors: "A. Radford, J. W. Kim et al." }],
        ["paper-1", null, { raw_title: "No authors at all", raw_reference: "N.", raw_authors: null }],
        ["paper-1", "cited-1", { kind: "library", raw_reference: null }], // Kaiming He
        ["paper-1", null, { raw_title: "Attention", raw_reference: "A.", raw_authors: "Vaswani A, Shazeer N" }],
        ["paper-1", null, { raw_title: "Only et al.", raw_reference: "E.", raw_authors: "et al." }],
        ["paper-1", "stub-1", { kind: "stub", raw_reference: null }], // Ada Lovelace
        ["paper-1", null, { raw_title: "BERT", raw_reference: "B.", raw_authors: "Devlin, J., Chang, M.-W." }],
        ["paper-1", null, { raw_title: "CLIP", raw_reference: "C.", raw_authors: "Radford A., Kim J.W." }],
      ],
    });
    await renderPanel();
    await waitForRows();
    const user = userEvent.setup();
    await sortByAuthor(user);
    await waitFor(() =>
      expect(titles()).toEqual([
        "BERT", // Devlin
        "Deep Residual Learning", // He
        "A Reference Paper", // Lovelace
        "CLIP", // Radford, then by title
        "Whisper", // Radford
        "Attention", // Vaswani
        "No authors at all", // no author: last, by title
        "Only et al.",
      ]),
    );
    // The order stays while the row is open: another segment, then All again.
    const segments = screen.getByRole("radiogroup", { name: "Citation type" });
    await user.click(within(segments).getByRole("radio", { name: /Unresolved/ }));
    expect(titles()[0]).toBe("BERT");
    await user.click(within(segments).getByRole("radio", { name: /All/ }));
    expect(titles()[1]).toBe("Deep Residual Learning");
    await user.click(screen.getByRole("button", { name: "Sort the list" }));
    expect(await screen.findByRole("menuitemradio", { name: "First author (A–Z)" })).toHaveAttribute("aria-checked", "true");
  });

  it("orders the Cited by list by the citing papers' first authors", async () => {
    const zed = makeDetail({ id: "citing-z", title: "By Zulu", authors: [{ id: "z", name: "Zed Zulu" }] });
    const ann = makeDetail({ id: "citing-a", title: "By Abbott", authors: [{ id: "a", name: "Abbott, Ann" }] });
    installFakeBackend({
      papers: [CITED, zed, ann],
      citations: [
        ["citing-z", "cited-1", { kind: "library", raw_reference: null }],
        ["citing-a", "cited-1", { kind: "library", raw_reference: null }],
      ],
    });
    await renderPanel(CITED, "in");
    await waitForRows();
    expect(titles()).toEqual(["By Zulu", "By Abbott"]);
    await sortByAuthor(userEvent.setup());
    await waitFor(() => expect(titles()).toEqual(["By Abbott", "By Zulu"]));
  });
});

describe("CitationsPanel — states", () => {
  it("reserves the rows while loading, from the counts", async () => {
    mockApi.GET.mockImplementation(() => new Promise(() => {}));
    const paper: PaperDetail = { ...CITING, reference_counts: { total: 4, linked: 4, in_library: 4, unresolved: 0, by_type: {} } };
    await renderPanel(paper);
    expect(screen.getByRole("status", { name: "Loading the list" }).children).toHaveLength(4);
  });

  it("says when there is nothing to list", async () => {
    installFakeBackend({ papers: [CITING], citations: [] });
    const out = await renderPanel();
    expect(await screen.findByText("No references recorded yet.")).toBeInTheDocument();
    out.unmount();
    await renderPanel(CITING, "in");
    expect(await screen.findByText("No paper in this library cites it yet.")).toBeInTheDocument();
  });
});
