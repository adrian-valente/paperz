/**
 * Review regression tests for T47 `note-markdown.tsx` — the note renderer must stay safe:
 * react-markdown without `rehype-raw` never renders raw HTML, and its default URL transform
 * strips `javascript:`/`data:` URLs from links. These tests pin that behavior (they should
 * PASS against a correct implementation).
 */
import { render, screen } from "@testing-library/react";

import { NoteMarkdown } from "@/components/annotations/note-markdown";
import { MAX_NOTE_CHARS } from "@/components/annotations/use-annotations";

describe("T47 review: note markdown safety", () => {
  it("does not render raw HTML from the note (no script/img/onerror)", () => {
    const { container } = render(
      <NoteMarkdown content={"<script>alert(1)</script><img src=x onerror=alert(1)><b>bold?</b>"} />,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    // The raw HTML is shown as inert text, not executed.
    expect(screen.getByTestId("annotation-note").textContent).toContain("<img src=x onerror=alert(1)>");
  });

  it("neutralizes javascript: and data: link URLs", () => {
    render(
      <NoteMarkdown
        content={"[evil](javascript:alert(1)) [data](data:text/html,<script>alert(1)</script>) [ok](https://example.org)"}
      />,
    );
    const links = Array.from(screen.getByTestId("annotation-note").querySelectorAll("a"));
    expect(links).toHaveLength(3);
    for (const link of links) {
      const href = link.getAttribute("href") ?? "";
      expect(href.toLowerCase().startsWith("javascript:")).toBe(false);
      expect(href.toLowerCase().startsWith("data:")).toBe(false);
    }
    const ok = links.find((l) => l.textContent === "ok");
    expect(ok?.getAttribute("href")).toBe("https://example.org");
    expect(ok?.getAttribute("rel")).toContain("noopener");
  });

  it("renders a maximum-length note without crashing", () => {
    const long = `${"- item\n".repeat(500)}\n\n${"word ".repeat(1800)}`;
    expect(long.length).toBeGreaterThan(MAX_NOTE_CHARS);
    const { container } = render(<NoteMarkdown content={long.slice(0, MAX_NOTE_CHARS)} />);
    expect(screen.getByTestId("annotation-note")).toBeInTheDocument();
    expect(container.querySelectorAll("li").length).toBe(500);
  });
});
