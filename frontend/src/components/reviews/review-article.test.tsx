/**
 * The review as an article (A7): the table of contents only for reviews with more than four
 * headings, its links focusing the heading; and the live swap that keeps the reader's place —
 * a new revision that adds text above the block the reader is looking at scrolls the page by
 * exactly that much, before paint.
 */
import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";

import { installDomStubs, makePaper } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";
import { papersByCitationKey } from "@/components/reviews/citations";
import { ReviewArticle } from "@/components/reviews/review-article";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

const PAPERS = papersByCitationKey([makePaper({ id: "paper-1", citation_key: "vaswani2017attention" })]);

/** The article with its text in state; the button swaps in the next revision, as a refetch would. */
function LiveArticle({ initial, next }: { initial: string; next: string }) {
  const [content, setContent] = useState(initial);
  return (
    <>
      <button type="button" onClick={() => setContent(next)}>
        Next revision
      </button>
      <ReviewArticle content={content} papers={PAPERS} />
    </>
  );
}

const sections = (count: number) =>
  Array.from({ length: count }, (_, index) => `## Section ${index + 1}\n\nText of section ${index + 1}.`).join("\n\n");

beforeEach(() => {
  installDomStubs();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ReviewArticle", () => {
  it("has no contents for a short review", async () => {
    renderWithProviders(<ReviewArticle content={sections(4)} papers={PAPERS} />);
    expect(await screen.findByRole("heading", { name: "Section 4" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Review contents" })).not.toBeInTheDocument();
  });

  it("lists the headings of a long review in its contents; a link focuses its heading", async () => {
    renderWithProviders(<ReviewArticle content={sections(6)} papers={PAPERS} />);
    const contents = await screen.findByRole("navigation", { name: "Review contents" });
    const links = within(contents).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual([
      "Section 1",
      "Section 2",
      "Section 3",
      "Section 4",
      "Section 5",
      "Section 6",
    ]);
    expect(links[2]).toHaveAttribute("href", "#review-section-3");
    await userEvent.setup().click(links[2] as HTMLElement);
    expect(screen.getByRole("heading", { name: "Section 3" })).toHaveFocus();
  });

  it("keeps the reader's place when a new revision adds text above it", async () => {
    // Lay the article out: each block 100 px tall, the article starting 300 px above the window.
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      const article = this.closest("[data-testid='review-article']");
      const root = article?.firstElementChild;
      if (this === article) return DOMRect.fromRect({ x: 0, y: -300, width: 640, height: 2000 });
      const index = root === null || root === undefined ? -1 : Array.from(root.children).indexOf(this);
      if (index === -1) return DOMRect.fromRect({ x: 0, y: 0, width: 0, height: 0 });
      return DOMRect.fromRect({ x: 0, y: -300 + index * 100, width: 640, height: 100 });
    });
    const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {});

    const first = "## A\n\nOne.\n\n## B\n\nTwo.\n\n## C\n\nThree.";
    const second = "## A\n\nOne.\n\nA new paragraph.\n\n## B\n\nTwo.\n\n## C\n\nThree.";
    renderWithProviders(<LiveArticle initial={first} next={second} />);
    await screen.findByRole("heading", { name: "C" });
    // Blocks: A(-300) One(-200) B(-100) Two(0): the reader is at "Two", under heading B.
    act(() => screen.getByRole("button", { name: "Next revision" }).click());
    await screen.findByText("A new paragraph.");
    // "Two" moved from 0 to 100: the page scrolls by 100 so it stays under the reader's eye.
    expect(scrollTo).toHaveBeenCalledWith({ top: window.scrollY + 100, behavior: "instant" });
  });
});
