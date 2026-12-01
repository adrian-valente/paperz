/**
 * Citation rendering tests (design §6.8): the `[@key]` parser (single, grouped with `;` or `,`,
 * mixed with text, absent) and the rendered review Markdown — a known key becomes a link to the
 * paper page, an unknown key renders as plain text (never a broken link), and grouped keys mix
 * both. Rendered through `ReviewMarkdown` (react-markdown + remark-gfm + the rehype plugin) so
 * the tests cover the real pipeline, inside a minimal router for the `Link`s.
 */
import { screen, within } from "@testing-library/react";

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

describe("ReviewMarkdown citation rendering", () => {
  it("renders a known [@key] as a link to the paper page", async () => {
    renderMarkdown("Attention models changed everything [@vaswani2017attention].");
    const link = await screen.findByRole("link", { name: "@vaswani2017attention" });
    expect(link).toHaveAttribute("href", "/papers/paper-0001");
    // The hover-card trigger wraps the link.
    expect(link.closest('[data-slot="hover-card-trigger"]')).not.toBeNull();
  });

  it("renders an unknown key as plain text, not a link", async () => {
    renderMarkdown("An invented key [@nope2020xyz] stays text.");
    expect(await screen.findByText(/\[@nope2020xyz\]/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "@nope2020xyz" })).not.toBeInTheDocument();
  });

  it("renders grouped keys [@a; @b]: known ones link, unknown ones stay text", async () => {
    renderMarkdown("Both [@vaswani2017attention; @nope2020xyz] and [@he2016resnet; @vaswani2017attention].");
    const knownLinks = await screen.findAllByRole("link", { name: "@vaswani2017attention" });
    expect(knownLinks).toHaveLength(2);
    for (const link of knownLinks) expect(link).toHaveAttribute("href", "/papers/paper-0001");
    expect(screen.getByRole("link", { name: "@he2016resnet" })).toHaveAttribute("href", "/papers/paper-0002");
    // The unknown key inside the group renders as plain text, in the same paragraph.
    const paragraph = knownLinks[0]?.closest("p");
    expect(paragraph).not.toBeNull();
    expect(within(paragraph as HTMLElement).getByText(/@nope2020xyz/)).toBeInTheDocument();
    expect(within(paragraph as HTMLElement).queryByRole("link", { name: "@nope2020xyz" })).not.toBeInTheDocument();
  });

  it("renders citations inside headings and list items, but not inside code", async () => {
    renderMarkdown("## Papers\n\n- see [@he2016resnet]\n\n`[@vaswani2017attention]` is a code span.");
    const heading = await screen.findByRole("heading", { level: 2, name: "Papers" });
    expect(heading).toBeInTheDocument();
    const listLink = screen.getByRole("link", { name: "@he2016resnet" });
    expect(listLink.closest("li")).not.toBeNull();
    // In the code span the raw text stays, no link is created.
    const code = screen.getByText("[@vaswani2017attention]");
    expect(code.tagName).toBe("CODE");
    expect(screen.queryByRole("link", { name: "@vaswani2017attention" })).not.toBeInTheDocument();
  });

  it("preserves the original separators of a grouped citation ([@a, @b] keeps its comma)", async () => {
    renderMarkdown("Comma group [@vaswani2017attention, @he2016resnet] and semicolon group [@he2016resnet; @vaswani2017attention].");
    const commaLink = (await screen.findAllByRole("link", { name: "@vaswani2017attention" }))[0] as HTMLElement;
    const paragraph = commaLink.closest("p") as HTMLElement;
    // The comma-separated group renders "[@a, @b]" — the comma (with its space) is preserved.
    expect(paragraph.textContent).toContain("[@vaswani2017attention, @he2016resnet]");
    // The semicolon group keeps "; ".
    expect(paragraph.textContent).toContain("[@he2016resnet; @vaswani2017attention]");
  });

  it("renders GFM tables and keeps citations working in cells", async () => {
    renderMarkdown("| Paper | Year |\n| --- | --- |\n| [@he2016resnet] | 2016 |");
    const cell = await screen.findByRole("link", { name: "@he2016resnet" });
    expect(cell.closest("td")).not.toBeNull();
  });
});
