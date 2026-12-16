/**
 * Chat citation tests (sprint 7): the `[@…]` parser (single, with a page, a range, groups
 * split on `;` — the `,` belongs to the page part) and the rendered answer — through
 * `ChatMarkdown` (react-markdown + the rehype plugin), so the tests cover the real pipeline:
 * a `verified` citation is a chip linking to the reader at the page, `page_unverified` links to
 * the paper with a "page not verified" mark, `unknown` is plain text (never a link), and
 * while the answer streams (no `citations` frame yet) the chips are neutral.
 */

import { screen } from "@testing-library/react";

import {
  chatCitationItemsIn,
  citationItemsOf,
  isCitationItem,
  lookupCitation,
  splitChatCitations,
} from "@/components/chat/chat-citations";
import { ChatMarkdown } from "@/components/chat/chat-markdown";
import type { ChatCitationOut } from "@/components/chat/chat-api";
import { installDomStubs } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

describe("splitChatCitations / citationItemsOf", () => {
  it("parses a single key and a page part", () => {
    expect(splitChatCitations("BERT masks [@devlin2019bert, p. 4] tokens.")).toEqual([
      { type: "text", text: "BERT masks " },
      { type: "citation", raw: "[@devlin2019bert, p. 4]", items: ["@devlin2019bert, p. 4"] },
      { type: "text", text: " tokens." },
    ]);
  });

  it("splits groups on ; only, keeping the page part of each item", () => {
    expect(citationItemsOf("[@a, p. 3; @b, pp. 4–6; @c]")).toEqual(["@a, p. 3", "@b, pp. 4–6", "@c"]);
    expect(chatCitationItemsIn("See [@a, p. 3; @b] and [@a, p. 3] again.")).toEqual(["@a, p. 3", "@b"]);
  });

  it("leaves plain brackets and code alone", () => {
    expect(splitChatCitations("plain [text] and [1] here")).toEqual([{ type: "text", text: "plain [text] and [1] here" }]);
    expect(citationItemsOf("not a citation")).toEqual([]);
  });

  it("accepts a short prefix before the @ and keys the item as written (S8)", () => {
    const segments = splitChatCitations("see [see @k, p. 4] now");
    expect(segments).toEqual([
      { type: "text", text: "see " },
      { type: "citation", raw: "[see @k, p. 4]", items: ["see @k, p. 4"] },
      { type: "text", text: " now" },
    ]);
  });

  it("does not let ] inside swallow a following bracket (S8)", () => {
    // "[@a] (cf. x]" is one citation [@a], not a group reaching the later "]".
    const segments = splitChatCitations("[@a] (cf. x] done");
    expect(segments).toEqual([
      { type: "citation", raw: "[@a]", items: ["@a"] },
      { type: "text", text: " (cf. x] done" },
    ]);
  });

  it("keeps the item as written (only trimmed); the lookup falls back to whitespace-normalized keys (item 5)", () => {
    // The backend keys the map with the item as written, only trimmed.
    expect(citationItemsOf("[@a,\n p. 3; @b]")).toEqual(["@a,\n p. 3", "@b"]);
    // The lookup matches the exact key first, then the whitespace-normalized one.
    expect(lookupCitation({ "@a, p. 3": VERIFIED }, "@a,\n p. 3")).toBe(VERIFIED);
    expect(lookupCitation({ "@a,  p. 3": VERIFIED }, "@a, p. 3")).toBe(VERIFIED);
    expect(lookupCitation({ "@a, p. 3": VERIFIED }, "@a, p. 4")).toBeUndefined();
  });

  it("applies the backend's item rule: only @key (optionally after a short prefix) is a citation (item 6)", () => {
    expect(isCitationItem("@a")).toBe(true);
    expect(isCitationItem("@a, p. 4")).toBe(true);
    expect(isCitationItem("see @a, p. 4")).toBe(true);
    expect(isCitationItem("see also @a")).toBe(true);
    expect(isCitationItem("cf. @c, p. 2")).toBe(true);
    expect(isCitationItem("e.g. @d")).toBe(true);
    expect(isCitationItem("A @ B")).toBe(false);
    expect(isCitationItem("user@host")).toBe(false);
    expect(isCitationItem("see above")).toBe(false);
    // Non-citation brackets stay plain text; a bracket followed by ( is a Markdown link.
    expect(splitChatCitations("x [A @ B] y")).toEqual([{ type: "text", text: "x [A @ B] y" }]);
    expect(splitChatCitations("x [user@host] y")).toEqual([{ type: "text", text: "x [user@host] y" }]);
    expect(splitChatCitations("[link](https://x.example) and [@a]")).toEqual([
      { type: "text", text: "[link](https://x.example) and " },
      { type: "citation", raw: "[@a]", items: ["@a"] },
    ]);
  });

  it("renders non-citation items of a mixed group as plain text with '; ' separators (items 6, 8)", async () => {
    renderWithProviders(
      <ChatMarkdown content={"Both [@a; see above; cf. @b] agree."} citations={{ "@a": VERIFIED, "cf. @b": VERIFIED }} />,
    );
    expect(await screen.findByRole("link", { name: "@a" })).toHaveAttribute("data-citation-status", "verified");
    // "cf. @b" is a citation (prefix before the @key); "see above" is plain text, separated by "; ".
    expect(screen.getByRole("link", { name: "cf. @b" })).toHaveAttribute("data-citation-status", "verified");
    const group = screen.getByRole("link", { name: "@a" }).closest("span")!;
    expect(group.textContent).toBe("@a; see above; cf. @b");
    expect(screen.queryByRole("link", { name: /see above/ })).toBeNull();
  });
});

const VERIFIED: ChatCitationOut = {
  citation_key: "a",
  paper_id: "paper-bert",
  page_from: 4,
  page_to: 4,
  status: "verified",
};

const CITATIONS: Record<string, ChatCitationOut> = {
  "@devlin2019bert, p. 4": {
    citation_key: "devlin2019bert",
    paper_id: "paper-bert",
    page_from: 4,
    page_to: 4,
    status: "verified",
  },
  "@he2016resnet, pp. 3–5": {
    citation_key: "he2016resnet",
    paper_id: "paper-resnet",
    page_from: 3,
    page_to: 5,
    status: "page_unverified",
  },
  "@unknown2020thing": {
    citation_key: "unknown2020thing",
    paper_id: null,
    page_from: null,
    page_to: null,
    status: "unknown",
  },
};

const ANSWER =
  "BERT masks 15% of tokens [@devlin2019bert, p. 4], unlike ResNet [@he2016resnet, pp. 3–5], and some claim [@unknown2020thing].";

describe("ChatMarkdown citations", () => {
  it("renders a verified citation as a chip linking to the reader at the page", async () => {
    renderWithProviders(<ChatMarkdown content={ANSWER} citations={CITATIONS} />);
    const chip = await screen.findByRole("link", { name: "@devlin2019bert, p. 4" });
    expect(chip).toHaveAttribute("data-citation-status", "verified");
    const href = chip.getAttribute("href") ?? "";
    expect(href).toContain(`/papers/paper-bert/read`);
    expect(href).toContain("page=4");
  });

  it("renders a page_unverified citation as a link to the paper with a not-verified mark", async () => {
    renderWithProviders(<ChatMarkdown content={ANSWER} citations={CITATIONS} />);
    const chip = await screen.findByRole("link", { name: /@he2016resnet, pp\. 3–5/ });
    expect(chip).toHaveAttribute("data-citation-status", "page_unverified");
    expect(chip).toHaveAttribute("title", expect.stringContaining("not verified"));
    expect(screen.getByText("(page not verified)")).toBeInTheDocument();
  });

  it("renders an unknown citation as plain text, never a link", async () => {
    renderWithProviders(<ChatMarkdown content={ANSWER} citations={CITATIONS} />);
    const chip = await screen.findByText("@unknown2020thing");
    expect(screen.queryByRole("link", { name: /unknown2020thing/ })).toBeNull();
    expect(chip).toHaveAttribute("data-citation-status", "unknown");
    expect(chip).toHaveAttribute("title", expect.stringContaining("Unverified citation"));
  });

  it("renders neutral chips while streaming (no citations frame yet)", async () => {
    renderWithProviders(<ChatMarkdown content={ANSWER} citations={null} />);
    const chip = await screen.findByText("@devlin2019bert, p. 4");
    expect(screen.queryByRole("link", { name: /@devlin2019bert/ })).toBeNull();
    expect(chip).toHaveAttribute("data-citation-item", "@devlin2019bert, p. 4");
    expect(chip).not.toHaveAttribute("data-citation-status");
  });

  it("splits a group into one chip per item", async () => {
    renderWithProviders(
      <ChatMarkdown
        content={"Both [@a, p. 3; @b] agree."}
        citations={{
          "@a, p. 3": CITATIONS["@devlin2019bert, p. 4"]!,
          "@b": CITATIONS["@unknown2020thing"]!,
        }}
      />,
    );
    expect(await screen.findByRole("link", { name: "@a, p. 3" })).toHaveAttribute("data-citation-status", "verified");
    expect(screen.getByText("@b")).toHaveAttribute("data-citation-status", "unknown");
  });

  it("renders an item missing from a known citations map as unknown (S9)", async () => {
    renderWithProviders(
      <ChatMarkdown content={"Claim [@notincitemap, p. 2]."} citations={{}} />,
    );
    const chip = await screen.findByText("@notincitemap, p. 2");
    expect(chip).toHaveAttribute("data-citation-status", "unknown");
    expect(screen.queryByRole("link", { name: /notincitemap/ })).toBeNull();
  });

  it("renders duplicate items of a group as two chips (indexed keys, S9)", async () => {
    renderWithProviders(
      <ChatMarkdown content={"Both [@a; @a] agree."} citations={{ "@a": CITATIONS["@devlin2019bert, p. 4"]! }} />,
    );
    const chips = await screen.findAllByRole("link", { name: "@a" });
    expect(chips.length).toBe(2);
  });

  it("never renders raw HTML or an external image", async () => {
    renderWithProviders(
      <ChatMarkdown
        content={"<b>bold</b> and <img src=\"https://evil.example/x.png\" alt=\"leak\">\n\n![pic](https://evil.example/p.png)"}
        citations={{}}
      />,
    );
    expect(await screen.findByText(/\[image/)).toBeInTheDocument();
    expect(document.body.querySelector("img")).toBeNull();
    expect(document.body.querySelector("b")).toBeNull();
    // No element carries the external URL (the raw HTML is escaped as text, never parsed).
    expect(document.body.querySelector('[src^="http"]')).toBeNull();
  });
});
