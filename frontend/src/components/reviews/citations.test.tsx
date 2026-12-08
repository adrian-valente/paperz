/**
 * Citation rendering tests (design §6.8; A7): the `[@key]` parser (single, grouped with `;` or
 * `,`, mixed with text, absent) and the rendered review Markdown — a known key becomes an
 * author–year link to the paper page ("(Vaswani, 2017)") with a card on hover or focus, an unknown
 * key renders as plain text read from the key (never a broken link), and grouped keys mix both. Rendered through `ReviewMarkdown` (react-markdown + remark-gfm + the rehype plugin) so
 * the tests cover the real pipeline, inside a minimal router for the `Link`s.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  citationKeysOf,
  papersByCitationKey,
  splitCitationKeys,
} from "@/components/reviews/citations";
import { ReviewMarkdown } from "@/components/reviews/review-markdown";
import { installDomStubs, makePaper } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

describe("splitCitationKeys / citationKeysOf", () => {
  it("parses a single key", () => {
    expect(splitCitationKeys("See [@vaswani2017attention] for details.")).toEqual([
      { type: "text", text: "See " },
      { type: "citation", raw: "[@vaswani2017attention]", keys: ["vaswani2017attention"] },
      { type: "text", text: " for details." },
    ]);
  });

  it("parses grouped keys with ; and , separators", () => {
    expect(splitCitationKeys("[@a; @b, @c]")).toEqual([
      { type: "citation", raw: "[@a; @b, @c]", keys: ["a", "b", "c"] },
    ]);
    expect(citationKeysOf("[@a; @b]")).toEqual(["a", "b"]);
    expect(citationKeysOf("[@a, @b]")).toEqual(["a", "b"]);
  });

  it("leaves text without citations untouched and ignores non-@ brackets", () => {
    expect(splitCitationKeys("plain [text] here")).toEqual([{ type: "text", text: "plain [text] here" }]);
    expect(splitCitationKeys("")).toEqual([]);
    expect(citationKeysOf("not a citation")).toEqual([]);
  });
});

const PAPER = makePaper({ id: "paper-0001", citation_key: "vaswani2017attention", title: "Attention Is All You Need" });
const PAPER2 = makePaper({
  id: "paper-0002",
  citation_key: "he2016resnet",
  title: "Deep Residual Learning",
  authors: [{ id: "a2", name: "Kaiming He" }],
  year: 2016,
});
const PAPERS = papersByCitationKey([PAPER, PAPER2]);

function renderMarkdown(content: string) {
  renderWithProviders(<ReviewMarkdown content={content} papers={PAPERS} />);
}

describe("ReviewMarkdown citation rendering (author–year)", () => {
  it("renders a known [@key] as an author–year link to the paper page, in parentheses", async () => {
    renderMarkdown("Attention models changed everything [@vaswani2017attention].");
    const link = await screen.findByRole("link", { name: "Vaswani, 2017" });
    expect(link).toHaveAttribute("href", "/papers/paper-0001");
    expect(link).toHaveAttribute("data-citation-key", "vaswani2017attention");
    expect(link.closest("p")?.textContent).toBe("Attention models changed everything (Vaswani, 2017).");
  });

  it("renders an unknown key as plain text read from the key, never a link", async () => {
    renderMarkdown("An invented key [@nope2020xyz] stays text.");
    const text = await screen.findByText("Nope, 2020");
    expect(text).toHaveAttribute("title", expect.stringContaining("@nope2020xyz"));
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("keeps a group none of whose keys resolves or reads as a key verbatim", async () => {
    renderMarkdown("Odd [@not-a-key; @also odd] here.");
    expect(await screen.findByText(/\[@not-a-key; @also odd\]/)).toBeInTheDocument();
  });

  it("renders grouped keys [@a; @b]: known ones link, unknown ones stay text, joined by semicolons", async () => {
    renderMarkdown("Both [@vaswani2017attention; @nope2020xyz] and [@he2016resnet; @vaswani2017attention].");
    const knownLinks = await screen.findAllByRole("link", { name: "Vaswani, 2017" });
    expect(knownLinks).toHaveLength(2);
    for (const link of knownLinks) expect(link).toHaveAttribute("href", "/papers/paper-0001");
    expect(screen.getByRole("link", { name: "He, 2016" })).toHaveAttribute("href", "/papers/paper-0002");
    const paragraph = knownLinks[0]?.closest("p") as HTMLElement;
    expect(paragraph.textContent).toBe("Both (Vaswani, 2017; Nope, 2020) and (He, 2016; Vaswani, 2017).");
    expect(within(paragraph).queryByRole("link", { name: /Nope/ })).not.toBeInTheDocument();
  });

  it("normalizes a comma group to semicolons (author–year labels contain commas)", async () => {
    renderMarkdown("Comma group [@vaswani2017attention, @he2016resnet].");
    const link = await screen.findByRole("link", { name: "Vaswani, 2017" });
    expect(link.closest("p")?.textContent).toBe("Comma group (Vaswani, 2017; He, 2016).");
  });

  it("renders citations inside headings and list items, but not inside code", async () => {
    renderMarkdown("## Papers\n\n- see [@he2016resnet]\n\n`[@vaswani2017attention]` is a code span.");
    const heading = await screen.findByRole("heading", { level: 2, name: "Papers" });
    expect(heading).toHaveAttribute("id", "review-papers");
    const listLink = screen.getByRole("link", { name: "He, 2016" });
    expect(listLink.closest("li")).not.toBeNull();
    // In the code span the raw text stays, no link is created.
    const code = screen.getByText("[@vaswani2017attention]");
    expect(code.tagName).toBe("CODE");
    expect(screen.queryByRole("link", { name: "Vaswani, 2017" })).not.toBeInTheDocument();
  });

  it("renders GFM tables and keeps citations working in cells", async () => {
    renderMarkdown("| Paper | Year |\n| --- | --- |\n| [@he2016resnet] | 2016 |");
    const cell = await screen.findByRole("link", { name: "He, 2016" });
    expect(cell.closest("td")).not.toBeNull();
  });

  it("tells apart two papers that read the same (a / b after the year)", async () => {
    const twin = makePaper({ id: "paper-0003", citation_key: "he2016identity", authors: [{ id: "a3", name: "Kaiming He" }], year: 2016 });
    renderWithProviders(
      <ReviewMarkdown content="[@he2016resnet] and [@he2016identity]." papers={papersByCitationKey([PAPER, PAPER2, twin])} />,
    );
    expect(await screen.findByRole("link", { name: "He, 2016b" })).toHaveAttribute("href", "/papers/paper-0002");
    expect(screen.getByRole("link", { name: "He, 2016a" })).toHaveAttribute("href", "/papers/paper-0003");
  });
});

describe("Citation card", () => {
  it("opens on keyboard focus with the paper's meta and Open paper; Tab moves into it, Esc closes it", async () => {
    const paper = makePaper({
      id: "paper-0009",
      citation_key: "olovsson2005selective",
      title: "Selective mass scaling for explicit finite element analyses",
      authors: [
        { id: "o1", name: "Lars Olovsson" },
        { id: "o2", name: "Kjell Simonsson" },
        { id: "o3", name: "Mattias Unosson" },
      ],
      year: 2005,
      venue: "International Journal for Numerical Methods in Engineering",
      status: "needs_pdf",
      pdf_status: "not_found",
    });
    renderWithProviders(
      <ReviewMarkdown content="Mass scaling [@olovsson2005selective] raises the step. [After](https://example.com)" papers={papersByCitationKey([paper])} />,
    );
    const user = userEvent.setup();
    const link = await screen.findByRole("link", { name: "Olovsson et al., 2005" });
    await user.tab();
    expect(link).toHaveFocus();
    const card = await screen.findByRole("dialog", { name: /About Selective mass scaling/ });
    expect(within(card).getByText("Selective mass scaling for explicit finite element analyses")).toBeInTheDocument();
    expect(within(card).getByText(/Lars Olovsson, Kjell Simonsson, Mattias Unosson · International Journal/)).toBeInTheDocument();
    expect(within(card).getByText("Needs PDF")).toBeInTheDocument();
    expect(within(card).getByText("@olovsson2005selective")).toBeInTheDocument();
    // Tab moves into the card, onto "Open paper".
    await user.tab();
    expect(within(card).getByRole("link", { name: "Open paper" })).toHaveFocus();
    expect(within(card).getByRole("link", { name: "Open paper" })).toHaveAttribute("href", "/papers/paper-0009");
    // Esc closes the card and returns to the citation.
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(link).toHaveFocus();
  });
});
