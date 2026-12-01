/**
 * Adversarial review tests (T35, focus (a)): the Markdown XSS surface of the review-page
 * renderer. react-markdown must not render raw HTML, `javascript:` URLs must not survive as
 * hrefs, a citation-shaped HTML payload must stay inert text, and a citation inside a link's
 * text must not become a nested anchor. Known/unknown/grouped keys are covered by
 * `../citations.test.tsx`; these tests attack the renderer.
 */
import { screen } from "@testing-library/react";

import { papersByCitationKey } from "@/components/reviews/citations";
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

const PAPER = makePaper({ id: "paper-0001", citation_key: "vaswani2017attention" });
const PAPERS = papersByCitationKey([PAPER]);

function renderMarkdown(content: string) {
  renderWithProviders(<ReviewMarkdown content={content} papers={PAPERS} />);
}

describe("ReviewMarkdown XSS surface", () => {
  it("does not render raw HTML (script / img / a) from the Markdown", async () => {
    renderMarkdown(
      'Before <script>alert("xss")</script> <img src=x onerror=alert(1)> <a href="javascript:alert(2)">rawlink</a> after',
    );
    const paragraph = await screen.findByText(/Before/, { selector: "p" });
    // No raw element is ever created: react-markdown surfaces the HTML as escaped text.
    expect(document.querySelector("script")).toBeNull();
    expect(document.querySelector("img")).toBeNull();
    expect(paragraph.innerHTML).toContain("&lt;script&gt;");
    expect(paragraph.innerHTML).toContain("&lt;img src=x onerror=alert(1)&gt;");
    expect(document.querySelectorAll('a[href^="javascript:"]')).toHaveLength(0);
    expect(document.querySelectorAll("a")).toHaveLength(0);
  });

  it("strips javascript: URLs from Markdown links; external http links open safely in a new tab", async () => {
    renderMarkdown("[click me](javascript:alert(1)) and [ok](https://example.com/paper)");
    const badText = await screen.findByText("click me");
    const bad = badText.closest("a");
    expect(bad).not.toBeNull();
    // react-markdown's url transform empties the unsafe href — it never reaches the DOM.
    expect(bad?.getAttribute("href") ?? "").not.toMatch(/^javascript:/i);
    expect(document.querySelectorAll('[href^="javascript:"]')).toHaveLength(0);
    const good = screen.getByRole("link", { name: "ok" });
    expect(good).toHaveAttribute("href", "https://example.com/paper");
    expect(good).toHaveAttribute("target", "_blank");
    expect(good.getAttribute("rel")).toContain("noopener");
  });

  it("keeps a citation-shaped HTML payload as inert text (no img, no link)", async () => {
    renderMarkdown("Evil [@<img src=x onerror=alert(1)>] and [@<script>alert(2)</script>] here.");
    await screen.findByText(/Evil/);
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("script")).toBeNull();
    // Neither key resolves to a paper, so no citation link is created for them.
    expect(screen.queryByRole("link", { name: /@<img/ })).not.toBeInTheDocument();
  });

  it("does not create a nested anchor when a citation appears inside a Markdown link's text", async () => {
    renderMarkdown("[see [@vaswani2017attention]](https://example.com)");
    const link = await screen.findByRole("link", { name: /see \[@vaswani2017attention\]/ });
    expect(link).toHaveAttribute("href", "https://example.com");
    // No nested <a> inside the external link, and no separate paper link for the key.
    expect(link.querySelector("a")).toBeNull();
    expect(screen.queryByRole("link", { name: "@vaswani2017attention" })).not.toBeInTheDocument();
  });

  it("still turns a known key into an in-app paper link next to the attack payloads", async () => {
    renderMarkdown("Cite [@vaswani2017attention] <b>not bold html</b>");
    const link = await screen.findByRole("link", { name: "@vaswani2017attention" });
    expect(link).toHaveAttribute("href", "/papers/paper-0001");
    expect(document.querySelector("b")).toBeNull();
  });
});
