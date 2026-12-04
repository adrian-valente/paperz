/**
 * Result-card tests (objective 4): the card renders the paper's title link, authors capped at 3
 * with "et al.", year, type badge, label chips and `matched_by` badges; passages render their
 * snippet segments as text with `<mark>` on `match` pieces — a `<script>` in a snippet is
 * escaped, never injected — with the page label and the reader deep link (chunk → `?page=&q=`,
 * annotation → `?annotation=`), plus the annotation's author and color dot.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen, within } from "@testing-library/react";

import { SearchResultCard } from "@/components/search/result-card";
import {
  authorsLabel,
  pageRangeLabel,
  passageText,
} from "@/components/search/passage-utils";
import { makePassage, makeResult } from "@/components/search/test-mocks";

function renderCard(result = makeResult()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRoute({
    component: () => (
      <QueryClientProvider client={queryClient}>
        <SearchResultCard result={result} />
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
  it("links the title to the paper page and caps authors at 3 + et al., with year, badges and chips", async () => {
    renderCard();
    expect(await screen.findByRole("link", { name: "Attention Is All You Need" })).toHaveAttribute(
      "href",
      "/papers/paper-1",
    );
    expect(
      screen.getByText("Ashish Vaswani, Noam Shazeer, Niki Parmar, et al. · 2017"),
    ).toBeInTheDocument();
    expect(screen.getByText("Method / tool / algorithm")).toBeInTheDocument();
    expect(screen.getByText("Transformers")).toBeInTheDocument();
    const badges = screen.getAllByTestId("matched-by").map((el) => el.textContent);
    expect(badges).toEqual(["text", "meaning"]);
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
    // The whole snippet is one link into the reader at page_from with the passage text as q.
    const link = within(passage).getByRole("link");
    const href = decodeURIComponent((link.getAttribute("href") ?? "").replaceAll("+", " "));
    expect(href).toContain("/papers/paper-1/read?");
    expect(href).toContain("page=4");
    expect(href).toContain("q=We show that attention is all you need.");
  });

  it("renders a single page as p. N and an annotation passage with author, color dot and ?annotation= link", async () => {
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
    const dot = within(passage).getByTestId("annotation-color-dot");
    expect(dot).toHaveStyle({ backgroundColor: "#ec4899" });
    const link = within(passage).getByRole("link");
    expect(link.getAttribute("href")).toContain("/papers/paper-1/read?annotation=ann-1");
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
    expect(await screen.findByText('<script>alert("x")</script>')).toBeInTheDocument();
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
      "A, B, C, et al.",
    );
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
