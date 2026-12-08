/**
 * Search result tests (objective 4; sprint 5 A8): the entry renders the paper's title link (the
 * query's words marked), one meta line (authors capped at 3 with "et al.", venue, year, type tag,
 * labels; "Not in your library" for a stub when references are included) and how it matched;
 * passages render their snippet segments as text with `<mark>` on `match` pieces — a `<script>`
 * in a snippet is escaped, never injected — with the page link into the reader (chunk →
 * `?page=&q=`, annotation → `?annotation=`), plus the annotation's author and colour.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen, within } from "@testing-library/react";

import type { ComponentProps } from "react";

import { SearchResultCard } from "@/components/search/result-card";
import {
  authorsLabel,
  highlightTerms,
  matchedByLabel,
  pageRangeLabel,
  passageText,
  queryTerms,
} from "@/components/search/passage-utils";
import { makePassage, makeResult } from "@/components/search/test-mocks";

function renderCard(
  result = makeResult(),
  props: Omit<ComponentProps<typeof SearchResultCard>, "result"> = {},
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => (
      <QueryClientProvider client={queryClient}>
        <ul>
          <SearchResultCard result={result} {...props} />
        </ul>
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  return render(<RouterProvider router={router} />);
}

describe("SearchResultCard — paper line", () => {
  it("links the title to the paper page, with one meta line and how it matched", async () => {
    renderCard(makeResult(), { query: "attention" });
    const title = await screen.findByRole("link", { name: "Attention Is All You Need" });
    expect(title).toHaveAttribute("href", "/papers/paper-1");
    expect(screen.getByRole("heading", { level: 2, name: "Attention Is All You Need" })).toBeInTheDocument();
    // The query's word is marked in the title.
    expect(within(title).getByText("Attention").tagName).toBe("MARK");
    const meta = screen.getByText("Ashish Vaswani, Noam Shazeer, Niki Parmar et al.").parentElement;
    expect(meta).toHaveTextContent("Ashish Vaswani, Noam Shazeer, Niki Parmar et al.·NeurIPS·2017·Method·Transformers");
    expect(screen.getByTestId("matched-by")).toHaveTextContent("text + meaning");
  });

  it("says a reference stub is not in the library when references are included", async () => {
    const stub = makeResult();
    stub.paper = { ...stub.paper, status: "queued", primary_type: null, labels: [], authors: [], venue: null };
    renderCard(stub, { scope: "all" });
    expect(await screen.findByText("Not in your library")).toBeInTheDocument();
    expect(screen.queryByText("Not classified")).not.toBeInTheDocument();
  });
});

describe("SearchResultCard — passages", () => {
  it("renders snippet segments with <mark> on match pieces, the page range and the chunk reader link", async () => {
    renderCard();
    const passage = await screen.findByTestId("passage");
    expect(passage).toHaveAttribute("data-kind", "chunk");
    expect(within(passage).getByText("pp. 4–5")).toBeInTheDocument();
    const mark = within(passage).getByText("attention");
    expect(mark.tagName).toBe("MARK");
    expect(within(passage).getByTestId("snippet")).toHaveTextContent(
      "We show that attention is all you need.",
    );
    // The page opens the reader at page_from with the passage text as q.
    const link = within(passage).getByRole("link", { name: "Open at pp. 4–5" });
    const href = decodeURIComponent((link.getAttribute("href") ?? "").replaceAll("+", " "));
    expect(href).toContain("/papers/paper-1/read?");
    expect(href).toContain("page=4");
    expect(href).toContain("q=We show that attention is all you need.");
  });

  it("renders a single page as p. N and an annotation passage with author, colour and ?annotation= link", async () => {
    renderCard(
      makeResult({
        passages: [
          makePassage({
            kind: "annotation",
            chunk_id: null,
            annotation_id: "ann-1",
            page_from: 7,
            page_to: 7,
            color: "pink",
            author: { id: "u1", name: "Ada" },
            snippet: [{ text: "highlighted ", match: false }, { text: "passage", match: true }],
          }),
        ],
      }),
    );
    const passage = await screen.findByTestId("passage");
    expect(passage).toHaveAttribute("data-kind", "annotation");
    expect(within(passage).getByText("p. 7")).toBeInTheDocument();
    expect(within(passage).getByText("Ada")).toBeInTheDocument();
    expect(passage).toHaveTextContent("Highlight by Ada");
    const dot = within(passage).getByTestId("annotation-color-dot");
    expect(dot.getAttribute("style")).toContain("var(--color-hl-pink)");
    const link = within(passage).getByRole("link", { name: "Open the highlight on p. 7" });
    expect(link.getAttribute("href")).toContain("/papers/paper-1/read?annotation=ann-1");
  });

  it("says 'Your highlight' for the signed-in user's annotation", async () => {
    renderCard(
      makeResult({
        passages: [
          makePassage({
            kind: "annotation",
            chunk_id: null,
            annotation_id: "ann-2",
            page_from: 3,
            page_to: 3,
            color: "yellow",
            author: { id: "me", name: "Adrian Valente" },
          }),
        ],
      }),
      { currentUserId: "me" },
    );
    const passage = await screen.findByTestId("passage");
    expect(passage).toHaveTextContent("Your highlight");
    expect(passage).not.toHaveTextContent("Adrian Valente");
  });

  it("never injects HTML from a snippet: a <script> segment stays escaped text", async () => {
    const { container } = renderCard(
      makeResult({
        passages: [
          makePassage({
            snippet: [
              { text: '<script>alert("x")</script>', match: false },
              { text: "<b>bold</b>", match: true },
            ],
          }),
        ],
      }),
    );
    const passage = await screen.findByTestId("passage");
    expect(within(passage).getByTestId("snippet")).toHaveTextContent('<script>alert("x")</script><b>bold</b>');
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    const mark = screen.getByText("<b>bold</b>");
    expect(mark.tagName).toBe("MARK");
  });
});

describe("pure helpers", () => {
  it("authorsLabel caps at 3 authors plus et al.", () => {
    expect(authorsLabel([{ name: "A" }])).toBe("A");
    expect(authorsLabel([{ name: "A" }, { name: "B" }, { name: "C" }])).toBe("A, B, C");
    expect(authorsLabel([{ name: "A" }, { name: "B" }, { name: "C" }, { name: "D" }])).toBe(
      "A, B, C et al.",
    );
  });

  it("queryTerms keeps the words to mark: no excluded terms, no 'or', no wildcard", () => {
    expect(queryTerms('"agent harness" -survey or prefix* a')).toEqual(["agent", "harness", "prefix"]);
    expect(queryTerms("  ")).toEqual([]);
  });

  it("highlightTerms marks whole words starting with a term, case-insensitively", () => {
    expect(highlightTerms("Mid-Harness: Harnesses for agents", ["harness"])).toEqual([
      { text: "Mid-", match: false },
      { text: "Harness", match: true },
      { text: ": ", match: false },
      { text: "Harnesses", match: true },
      { text: " for agents", match: false },
    ]);
    expect(highlightTerms("Rehearsal", ["harness"])).toEqual([{ text: "Rehearsal", match: false }]);
    expect(highlightTerms("Plain", [])).toEqual([{ text: "Plain", match: false }]);
  });

  it("matchedByLabel joins the ways a result matched", () => {
    expect(matchedByLabel(["fulltext", "semantic"])).toBe("text + meaning");
    expect(matchedByLabel(["semantic"])).toBe("meaning");
  });

  it("pageRangeLabel: p. N for one page, pp. N–M for a range, null without a page", () => {
    expect(pageRangeLabel(4, 4)).toBe("p. 4");
    expect(pageRangeLabel(4, 5)).toBe("pp. 4–5");
    expect(pageRangeLabel(4, null)).toBe("p. 4");
    expect(pageRangeLabel(null, null)).toBeNull();
  });

  it("passageText joins the segments without marks and caps at 200 chars", () => {
    const long = "x".repeat(300);
    const passage = makePassage({
      snippet: [
        { text: long, match: true },
        { text: "tail", match: false },
      ],
    });
    expect(passageText(passage).length).toBe(200);
    expect(passageText(makePassage()).length).toBeLessThanOrEqual(200);
  });
});
