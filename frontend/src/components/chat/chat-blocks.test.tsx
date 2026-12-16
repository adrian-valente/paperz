/**
 * The block split of a live answer (S7): `splitMarkdownBlocks` splits only at blank lines that
 * are block boundaries in Markdown too (outside fenced code blocks, and not inside a loose list
 * or a table), and `LiveAnswer` renders the finished blocks memoized plus the growing tail —
 * the HTML is identical to whole-content rendering (tested with a fixture streamed in chunks,
 * citations and the general-knowledge callout included).
 */

import { cleanup, screen, waitFor } from "@testing-library/react";
import { act, useState } from "react";

import { splitMarkdownBlocks } from "@/components/chat/chat-blocks";
import { ChatMarkdown } from "@/components/chat/chat-markdown";
import { LiveAnswer } from "@/components/chat/live-answer";
import { installDomStubs } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

describe("splitMarkdownBlocks", () => {
  it("splits at blank lines between paragraphs", () => {
    expect(splitMarkdownBlocks("A\n\nB\n\nC")).toEqual(["A", "B", "C"]);
    expect(splitMarkdownBlocks("A\n\nB\n\nmore of B")).toEqual(["A", "B", "more of B"]);
  });

  it("does not split inside a fenced code block", () => {
    const content = "intro\n\n```\ncode\n\nwith blank\n```\n\nafter";
    expect(splitMarkdownBlocks(content)).toEqual(["intro", "```\ncode\n\nwith blank\n```", "after"]);
  });

  it("does not split a loose list at blank lines between items", () => {
    const content = "- one\n\n- two\n\nparagraph";
    expect(splitMarkdownBlocks(content)).toEqual(["- one\n\n- two", "paragraph"]);
  });

  it("does not split a table at a blank line before a row", () => {
    const content = "| a | b |\n|---|---|\n\n| 1 | 2 |\n\ntext";
    expect(splitMarkdownBlocks(content)).toEqual(["| a | b |\n|---|---|\n\n| 1 | 2 |", "text"]);
  });

  it("matches closing fences by character and length (item 2)", () => {
    // A ``` line does not close a ```` fence; a ~~~ line does not close a ``` fence.
    expect(splitMarkdownBlocks("````\n```\nx\n```\n````\n\nafter")).toEqual(["````\n```\nx\n```\n````", "after"]);
    expect(splitMarkdownBlocks("```\n~~~\nx\n~~~\n```\n\nafter")).toEqual(["```\n~~~\nx\n~~~\n```", "after"]);
    // A shorter fence does not close a longer one.
    expect(splitMarkdownBlocks("````\n```\n\nafter")).toEqual(["````\n```\n\nafter"]);
  });

  it("does not split before a fence indented as list content (N3)", () => {
    const content = "- item\n\n    ```\n    code\n    ```\n\nnext";
    expect(splitMarkdownBlocks(content)).toEqual(["- item\n\n    ```\n    code\n    ```", "next"]);
    // A top-level fence after a blank line is still a boundary.
    expect(splitMarkdownBlocks("para\n\n```\ncode\n```\n\nnext")).toEqual(["para", "```\ncode\n```", "next"]);
  });

  it("keeps blank lines inside list continuations, indented code and HTML comments (item 2)", () => {
    expect(splitMarkdownBlocks("- item\n\n  continuation\n\nnext")).toEqual(["- item\n\n  continuation", "next"]);
    expect(splitMarkdownBlocks("para\n\n    code one\n\n    code two\n\nafter")).toEqual([
      "para\n\n    code one\n\n    code two",
      "after",
    ]);
    expect(splitMarkdownBlocks("<!-- a\n\nb -->\n\ntext")).toEqual(["<!-- a\n\nb -->", "text"]);
  });

  it("keeps one block when a link/footnote definition appears anywhere (definitions are document-wide, item 2)", () => {
    const content = "uses [ref]\n\npara\n\n[ref]: https://x\n\nmore";
    expect(splitMarkdownBlocks(content)).toEqual([content]);
    expect(splitMarkdownBlocks("[^1] footnote use\n\ntext\n\n[^1]: note")).toEqual([
      "[^1] footnote use\n\ntext\n\n[^1]: note",
    ]);
  });

  it("keeps a single block when there is no blank line", () => {
    expect(splitMarkdownBlocks("one\ntwo\nthree")).toEqual(["one\ntwo\nthree"]);
    expect(splitMarkdownBlocks("")).toEqual([]);
  });
});

const FIXTURE = [
  "BERT masks **15%** of tokens [@devlin2019bert, p. 4] and see [later ref] and a footnote[^1].",
  "",
  "Second paragraph with a [link](https://example.com/x) and more text.",
  "",
  "- list one",
  "- list two",
  "",
  "  continuation paragraph of list two",
  "",
  "- item with a fence inside:",
  "",
  "  ```",
  "  fenced code in the item",
  "  ```",
  "",
  "- item with a deeper-indented fence:",
  "",
  "    ```",
  "    deeper fenced code, still list content",
  "    ```",
  "",
  "after the list",
  "",
  "> [!GENERAL]",
  "> Backpropagation was popularized in 1986.",
  "",
  "````",
  "```",
  "nested three-backtick line inside a four-backtick fence",
  "```",
  "````",
  "",
  "```",
  "~~~",
  "tilde line inside a backtick fence",
  "~~~",
  "```",
  "",
  "before the indented code",
  "",
  "    indented code line one",
  "",
  "    indented code line two",
  "",
  "after the code",
  "",
  "<!-- an HTML comment",
  "",
  "spanning blank lines -->",
  "",
  "text after the comment",
  "",
  "[later ref]: https://example.com/later",
  "[^1]: the footnote note",
].join("\n");

const CITATIONS = {
  "@devlin2019bert, p. 4": {
    citation_key: "devlin2019bert",
    paper_id: "paper-bert",
    page_from: 4,
    page_to: 4,
    status: "verified" as const,
  },
};

describe("LiveAnswer renders identically to whole-content rendering", () => {
  it("produces the same HTML when streamed in many chunks (S7)", async () => {
    // Whole-content render.
    renderWithProviders(<ChatMarkdown content={FIXTURE} citations={CITATIONS} />);
    await screen.findByText(/15%/);
    const wholeHtml = document.body.innerHTML;
    cleanup();

    // Streamed in chunks (growing tail), through LiveAnswer, re-rendered via state.
    let setContent!: (content: string) => void;
    function Harness() {
      const [content, set] = useState("");
      setContent = set;
      return <LiveAnswer content={content} citations={CITATIONS} />;
    }
    renderWithProviders(<Harness />);
    await waitFor(() => expect(typeof setContent).toBe("function"));
    const chunkSize = 17;
    for (let i = 0; i < FIXTURE.length; i += chunkSize) {
      const next = FIXTURE.slice(0, i + chunkSize);
      await act(async () => {
        setContent(next);
      });
    }
    await screen.findByText(/15%/);
    // Same DOM: attribute order and inter-block whitespace are insignificant.
    const canonical = (html: string): string => {
      const doc = new DOMParser().parseFromString(html, "text/html");
      const walk = (node: Node): string => {
        if (node.nodeType === Node.TEXT_NODE) return (node.textContent ?? "").trim() === "" ? "" : node.textContent!;
        const el = node as Element;
        const attrs = [...el.attributes]
          .map((a) => `${a.name}=${JSON.stringify(a.value)}`)
          .sort()
          .join(" ");
        const tag = el.tagName.toLowerCase();
        return `<${attrs ? tag + " " + attrs : tag}>${[...el.childNodes].map(walk).join("")}</${tag}>`;
      };
      return [...doc.body.childNodes].map(walk).join("");
    };
    expect(canonical(document.body.innerHTML)).toBe(canonical(wholeHtml));
    // The citation chip and the callout render the same as whole-content.
    expect(screen.getByRole("link", { name: "@devlin2019bert, p. 4" })).toHaveAttribute("data-citation-status", "verified");
    expect(screen.getByLabelText("General knowledge, not from your papers")).toBeInTheDocument();
  });
});
