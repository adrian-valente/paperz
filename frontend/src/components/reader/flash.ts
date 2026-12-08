/**
 * Flashing a deep-linked passage on a rendered page (planning T43): `?page=N&q=<text>` wraps the
 * matching spans of the page's text layer in `<mark class="passage-flash">` for a few seconds, or
 * flashes the page edge when the passage is not found. Matching goes through `passage.ts`
 * (whitespace/hyphenation-normalized, case-insensitive); this module maps the normalized match
 * back onto the text layer's DOM text nodes.
 */

import { findPassage, normalizeText } from "@/components/reader/passage";

/** Class put on the `<mark>` elements wrapping the matched passage. */
export const PASSAGE_FLASH_CLASS = "passage-flash";
/** Class put on the page element when the passage is not found (page-edge flash). */
export const PAGE_FLASH_CLASS = "page-flash";

/** How long a flash stays visible, in ms. */
export const FLASH_MS = 4000;
/** The flash fades out over its last this many ms (`FLASH_FADING_CLASS`, a transition). */
export const FLASH_FADE_MS = 400;
/** Class put on the marks and the page edge while the flash fades out. */
export const FLASH_FADING_CLASS = "flash-fading";

interface RawChar {
  node: Text;
  offset: number;
}

/**
 * Walk the text nodes under `container` (the page element; its `.textLayer` when present) and
 * build the raw text with a per-character map back to `(text node, offset)`. A line break is
 * inserted between text nodes, so hyphenation split across spans dehyphenates in normalization.
 */
function collectRawText(container: HTMLElement): { raw: string; sources: (RawChar | null)[] } {
  const textLayer = container.classList.contains("textLayer")
    ? container
    : (container.querySelector(".textLayer") ?? container);
  const walker = document.createTreeWalker(textLayer, NodeFilter.SHOW_TEXT);
  let raw = "";
  const sources: (RawChar | null)[] = [];
  let previous: Text | null = null;
  let node = walker.nextNode() as Text | null;
  while (node != null) {
    if (previous != null) {
      raw += "\n";
      sources.push(null);
    }
    for (let offset = 0; offset < node.data.length; offset += 1) {
      raw += node.data[offset];
      sources.push({ node, offset });
    }
    previous = node;
    node = walker.nextNode() as Text | null;
  }
  return { raw, sources };
}

/**
 * Wrap the passage `query` (its `occurrence`-th match on the page, 0-based) in `container`'s text
 * layer in `<mark class="passage-flash">`. Returns whether the passage was found and highlighted.
 */
export function highlightPassage(container: HTMLElement, query: string, occurrence = 0): boolean {
  const { raw, sources } = collectRawText(container);
  const normalized = normalizeText(raw);
  const match = findPassage(raw, query, occurrence);
  if (match == null || normalized.map.length === 0) return false;
  const rawStart = normalized.map.at(match.start);
  const rawLast = normalized.map.at(match.end - 1);
  if (rawStart == null || rawLast == null) return false;
  const rawEnd = rawLast + 1;

  // Group the covered raw range into contiguous runs per text node and wrap each run.
  const runs = new Map<Text, { start: number; end: number }>();
  for (let i = rawStart; i < rawEnd; i += 1) {
    const source = sources.at(i);
    if (source == null) continue;
    const run = runs.get(source.node);
    if (run == null) runs.set(source.node, { start: source.offset, end: source.offset + 1 });
    else run.end = Math.max(run.end, source.offset + 1);
  }
  for (const [node, run] of runs) {
    wrapRun(node, run.start, run.end);
  }
  return runs.size > 0;
}

/** Wrap `node`'s characters `[start, end)` in a flash `<mark>`. */
function wrapRun(node: Text, start: number, end: number): void {
  let target = node;
  if (start > 0) target = node.splitText(start);
  const length = end - start;
  if (length < target.data.length) target.splitText(length);
  const mark = node.ownerDocument.createElement("mark");
  mark.className = PASSAGE_FLASH_CLASS;
  const parent = target.parentNode;
  if (parent == null) return;
  parent.replaceChild(mark, target);
  mark.appendChild(target);
}

/** Remove all passage-flash marks under `container` (unwrapping the marked text). */
export function clearPassageFlash(container: HTMLElement): void {
  for (const mark of Array.from(container.querySelectorAll(`mark.${PASSAGE_FLASH_CLASS}`))) {
    const parent = mark.parentNode;
    if (parent == null) continue;
    while (mark.firstChild != null) parent.insertBefore(mark.firstChild, mark);
    parent.removeChild(mark);
    parent.normalize();
  }
}

/** Start fading the flash out: the marks under `container` and its page-edge flash. */
export function fadeFlash(container: HTMLElement): void {
  for (const mark of Array.from(container.querySelectorAll(`mark.${PASSAGE_FLASH_CLASS}`))) {
    mark.classList.add(FLASH_FADING_CLASS);
  }
  if (container.classList.contains(PAGE_FLASH_CLASS)) container.classList.add(FLASH_FADING_CLASS);
}

/** Add `className` to `element` for `ms` milliseconds (the flash). Returns a cancel function. */
export function flashClass(element: HTMLElement, className: string, ms: number): () => void {
  element.classList.add(className);
  const timer = setTimeout(() => element.classList.remove(className, FLASH_FADING_CLASS), ms);
  return () => {
    clearTimeout(timer);
    element.classList.remove(className, FLASH_FADING_CLASS);
  };
}
