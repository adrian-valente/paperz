/**
 * Passage flash on the text layer (planning T43): `highlightPassage` maps the normalized match
 * from `passage.ts` back onto the text layer's DOM text nodes and wraps it in `<mark
 * class="passage-flash">`; `clearPassageFlash` unwraps it again. `flashClass` adds a class for a
 * while (the page-edge flash when the passage is not found).
 */

import {
  clearPassageFlash,
  flashClass,
  FLASH_MS,
  highlightPassage,
  PAGE_FLASH_CLASS,
  PASSAGE_FLASH_CLASS,
} from "@/components/reader/flash";

/** Build a page element with a `.textLayer` of spans, like pdf.js renders. */
function makePage(spans: string[]): HTMLElement {
  const page = document.createElement("div");
  page.setAttribute("data-reader-page", "1");
  const layer = document.createElement("div");
  layer.className = "textLayer";
  for (const text of spans) {
    const span = document.createElement("span");
    span.textContent = text;
    layer.appendChild(span);
  }
  page.appendChild(layer);
  document.body.appendChild(page);
  return page;
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("highlightPassage", () => {
  it("wraps the matching spans of the text layer in a flash mark", () => {
    const page = makePage([
      "Attention Is All You Need. We propose a new simple network",
      "architecture, the Transformer, based solely on attention",
      "mechanisms, dispensing with recurrence entirely.",
    ]);
    const found = highlightPassage(page, "the transformer, based solely on attention");
    expect(found).toBe(true);
    const marks = page.querySelectorAll(`mark.${PASSAGE_FLASH_CLASS}`);
    expect(marks.length).toBeGreaterThan(0);
    const marked = Array.from(marks)
      .map((mark) => mark.textContent)
      .join("");
    expect(marked.toLowerCase()).toBe("the transformer, based solely on attention");
    // the rest of the text layer is untouched
    expect(page.querySelector(".textLayer")?.textContent?.toLowerCase()).toContain(
      "dispensing with recurrence entirely.",
    );
  });

  it("matches across spans with hyphenation and line breaks", () => {
    const page = makePage(["...a new simple network architec-", "ture, the Transformer, based solely..."]);
    const found = highlightPassage(page, "network architecture, the transformer");
    expect(found).toBe(true);
    const marked = Array.from(page.querySelectorAll("mark"))
      .map((mark) => mark.textContent)
      .join("");
    expect(marked.toLowerCase()).toBe("network architec-ture, the transformer");
  });

  it("returns false when the passage is not on the page", () => {
    const page = makePage(["Some text on the page."]);
    expect(highlightPassage(page, "not present at all")).toBe(false);
    expect(page.querySelectorAll("mark")).toHaveLength(0);
  });

  it("clearPassageFlash unwraps the marks and restores the text nodes", () => {
    const page = makePage(["Hello world, this is a test."]);
    expect(highlightPassage(page, "world, this")).toBe(true);
    expect(page.querySelectorAll("mark")).toHaveLength(1);
    clearPassageFlash(page);
    expect(page.querySelectorAll("mark")).toHaveLength(0);
    expect(page.querySelector(".textLayer")?.textContent).toBe("Hello world, this is a test.");
  });
});

describe("flashClass", () => {
  it("adds the class and removes it after the timeout", () => {
    vi.useFakeTimers();
    try {
      const el = document.createElement("div");
      const cancel = flashClass(el, PAGE_FLASH_CLASS, FLASH_MS);
      expect(el).toHaveClass(PAGE_FLASH_CLASS);
      vi.advanceTimersByTime(FLASH_MS + 1);
      expect(el).not.toHaveClass(PAGE_FLASH_CLASS);
      expect(cancel).toBeInstanceOf(Function);
    } finally {
      vi.useRealTimers();
    }
  });
});
