/**
 * Search in the PDF (sprint 5, slide 08): the text of every page, read once from pdf.js
 * (`page.getTextContent()`, in the worker) when the search first opens, and matched like the
 * deep-link passages (`passage.ts`: case-insensitive, whitespace and hyphenation normalized).
 *
 * The page text joins the text items with a line break, exactly like `flash.ts` reads the
 * rendered text layer (one span per item), so the n-th match here is the n-th match the flash
 * finds on the page: a jump flashes the hit that was clicked, not the first one on its page.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { allMatchesInNormalized, normalizeText, type NormalizedText } from "@/components/reader/passage";
import type { PdfDocumentLike } from "@/components/reader/reader-types";

/** Results beyond this are not listed (the count says "500+"). */
export const SEARCH_RESULT_LIMIT = 500;
/** Characters of context shown on each side of a hit. */
const SNIPPET_CONTEXT = 48;

/** The part of a pdf.js text item the index reads (marked-content items have no `str`). */
interface TextItemLike {
  str: string;
  transform?: readonly number[];
  height?: number;
}

function isTextItem(item: unknown): item is TextItemLike {
  return typeof item === "object" && item !== null && typeof (item as { str?: unknown }).str === "string";
}

/** One page's searchable text. */
export interface PageText {
  /** Items joined by `\n` (the text layer's reading). */
  raw: string;
  normalized: NormalizedText;
  /** Start offset in `raw` of each kept item, and its top as a fraction of the page height. */
  itemStarts: number[];
  itemTops: (number | null)[];
  /** Whether the page has any text at all (a scanned page has none). */
  hasText: boolean;
}

/** Build a page's searchable text from `getTextContent().items`; `pageHeight` at scale 1. */
export function buildPageText(items: readonly unknown[], pageHeight: number): PageText {
  const parts: string[] = [];
  const itemStarts: number[] = [];
  const itemTops: (number | null)[] = [];
  let offset = 0;
  for (const item of items) {
    if (!isTextItem(item)) continue;
    if (parts.length > 0) offset += 1; // the "\n" joining this item to the previous one
    itemStarts.push(offset);
    const baseline = item.transform?.[5];
    const height = item.height ?? 0;
    itemTops.push(
      baseline != null && pageHeight > 0 ? Math.min(1, Math.max(0, 1 - (baseline + height) / pageHeight)) : null,
    );
    parts.push(item.str);
    offset += item.str.length;
  }
  const raw = parts.join("\n");
  return { raw, normalized: normalizeText(raw), itemStarts, itemTops, hasText: raw.trim() !== "" };
}

/** One hit of the search, with its context. */
export interface SearchHit {
  /** 1-based page. */
  page: number;
  /** Which match on its page (0-based), for the flash. */
  occurrence: number;
  before: string;
  match: string;
  after: string;
  /** Top of the hit's text item as a fraction of the page height (null: unknown). */
  top: number | null;
}

function rawIndex(text: PageText, normalizedIndex: number): number {
  return text.normalized.map.at(Math.min(normalizedIndex, text.normalized.map.length - 1)) ?? 0;
}

function itemTopAt(text: PageText, rawOffset: number): number | null {
  let found: number | null = null;
  for (let i = 0; i < text.itemStarts.length; i += 1) {
    if ((text.itemStarts[i] ?? Infinity) > rawOffset) break;
    found = text.itemTops[i] ?? null;
  }
  return found;
}

function collapse(text: string): string {
  return text.replace(/\s+/g, " ");
}

/**
 * Search `query` in the pages read so far (`pages[n-1]` = page n, `undefined` while not read).
 * At most `limit` hits, in reading order; `truncated` when there were more.
 */
export function searchPages(
  pages: readonly (PageText | undefined)[],
  query: string,
  limit = SEARCH_RESULT_LIMIT,
): { hits: SearchHit[]; truncated: boolean } {
  const needle = normalizeText(query).text.trim();
  const hits: SearchHit[] = [];
  if (needle === "") return { hits, truncated: false };
  for (let index = 0; index < pages.length; index += 1) {
    const text = pages[index];
    if (text == null || !text.hasText) continue;
    const matches = allMatchesInNormalized(text.normalized.text, needle, limit - hits.length + 1);
    for (let occurrence = 0; occurrence < matches.length; occurrence += 1) {
      if (hits.length >= limit) return { hits, truncated: true };
      const match = matches[occurrence]!;
      const start = rawIndex(text, match.start);
      const end = rawIndex(text, match.end - 1) + 1;
      const from = Math.max(0, start - SNIPPET_CONTEXT);
      const to = Math.min(text.raw.length, end + SNIPPET_CONTEXT);
      hits.push({
        page: index + 1,
        occurrence,
        before: `${from > 0 ? "…" : ""}${collapse(text.raw.slice(from, start)).trimStart()}`,
        match: collapse(text.raw.slice(start, end)),
        after: `${collapse(text.raw.slice(end, to)).trimEnd()}${to < text.raw.length ? "…" : ""}`,
        top: itemTopAt(text, start),
      });
    }
  }
  return { hits, truncated: false };
}

export interface PdfTextIndex {
  /** Pages read so far (`pages[n-1]` = page n). */
  pages: readonly (PageText | undefined)[];
  /** How many pages have been read. */
  read: number;
  total: number;
  /** Read every page (idempotent); called when the search opens. */
  readAll: () => void;
  /** `true` once the first pages were read and none has any text (a scan: no text layer). */
  noText: boolean;
}

/** How many leading pages decide whether the PDF has a text layer at all. */
export const TEXT_PROBE_PAGES = 3;

/**
 * The searchable text of `doc`, read lazily: the first {@link TEXT_PROBE_PAGES} pages right away
 * (to know whether the PDF has a text layer), the rest when `readAll()` is called. Pages are read
 * one after the other (pdf.js extracts them in its worker), so the main thread never blocks.
 */
export function usePdfTextIndex(doc: PdfDocumentLike | null, pageHeights: readonly number[] | null): PdfTextIndex {
  const [pages, setPages] = useState<(PageText | undefined)[]>([]);
  const [wantAll, setWantAll] = useState(false);
  const [indexedDoc, setIndexedDoc] = useState<PdfDocumentLike | null>(doc);
  // A new document starts a new index (adjusted during render, not in an effect).
  if (indexedDoc !== doc) {
    setIndexedDoc(doc);
    setPages([]);
    setWantAll(false);
  }
  // The pages already read, for the loop below to skip (it restarts when the target grows).
  const pagesRef = useRef(pages);
  useEffect(() => {
    pagesRef.current = pages;
  }, [pages]);

  const total = doc?.numPages ?? 0;
  const target = wantAll ? total : Math.min(TEXT_PROBE_PAGES, total);
  const read = pages.filter((page) => page != null).length;

  useEffect(() => {
    if (doc == null || pageHeights == null) return;
    let cancelled = false;
    const store = (n: number, text: PageText): void => {
      setPages((previous) => {
        const next = [...previous];
        next[n - 1] = text;
        return next;
      });
    };
    void (async () => {
      for (let n = 1; n <= target; n += 1) {
        if (cancelled) return;
        if (pagesRef.current[n - 1] != null) continue;
        try {
          const page = await doc.getPage(n);
          const content = await page.getTextContent();
          if (cancelled) return;
          store(n, buildPageText(content.items, pageHeights[n - 1] ?? 0));
        } catch {
          // An unreadable page counts as a page without text.
          if (!cancelled) store(n, buildPageText([], 0));
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [doc, target, pageHeights]);

  const readAll = useCallback(() => setWantAll(true), []);
  const probe = pages.slice(0, Math.min(TEXT_PROBE_PAGES, total));
  const noText =
    total > 0 && probe.length === Math.min(TEXT_PROBE_PAGES, total) && probe.every((page) => page != null && !page.hasText);
  return { pages, read, total, readAll, noText };
}
