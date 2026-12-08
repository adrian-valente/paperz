/**
 * Passage matching for reader deep links (`?page=N&q=<text>`; planning T43): the text of a search
 * result or a citation context is flashed on the page it was found on. Everything here is pure
 * and unit-tested on real-looking PDF text with hyphenation and line breaks; `flash.ts` maps the
 * match back onto the text layer's DOM nodes.
 *
 * Normalization: lowercase, soft hyphens removed, a hyphen directly followed by a line break is
 * dropped (dehyphenation: "exam-\nple" → "example"), and every run of whitespace collapses to a
 * single space. Matching is case-insensitive; when the passage is long (≥ {@link
 * PASSAGE_MIN_PREFIX} normalized chars) and the full passage is not found, its prefix of that
 * length is matched instead — search snippets are often truncated.
 */

/** Minimum length of the prefix matched when the full passage is not found on the page. */
export const PASSAGE_MIN_PREFIX = 40;

export interface NormalizedText {
  /** The normalized string. */
  text: string;
  /** `map[i]` is the index in the raw string of normalized character `i`. */
  map: number[];
}

const SOFT_HYPHEN = "\u00AD";

/** Normalize `raw` for matching, keeping a map back to raw indices. */
export function normalizeText(raw: string): NormalizedText {
  let text = "";
  const map: number[] = [];
  let i = 0;
  while (i < raw.length) {
    const char = raw.charAt(i);
    if (char === SOFT_HYPHEN) {
      i += 1;
      continue;
    }
    if (char === "-" && i + 1 < raw.length && isLineBreakAhead(raw, i + 1)) {
      // Dehyphenate: drop the hyphen and the following line break + indentation.
      i += 1;
      while (i < raw.length && /\s/.test(raw.charAt(i))) i += 1;
      continue;
    }
    if (/\s/.test(char)) {
      if (text.length > 0 && !text.endsWith(" ")) {
        text += " ";
        map.push(i);
      }
      i += 1;
      continue;
    }
    const lower = char.toLowerCase();
    text += lower.length === 1 ? lower : char;
    map.push(i);
    i += 1;
  }
  return { text, map };
}

/** Whether `raw` has a line break within the whitespace run starting at `index`. */
function isLineBreakAhead(raw: string, index: number): boolean {
  let i = index;
  while (i < raw.length && /\s/.test(raw.charAt(i))) {
    const char = raw.charAt(i);
    if (char === "\n" || char === "\r") return true;
    i += 1;
  }
  return false;
}

/** A match in normalized coordinates: `[start, end)` offsets into the normalized page text. */
export interface PassageMatch {
  start: number;
  end: number;
}

/**
 * Every non-overlapping occurrence of the already-normalized `needle` in `normalized`, in order,
 * at most `limit`.
 */
export function allMatchesInNormalized(normalized: string, needle: string, limit = Infinity): PassageMatch[] {
  const matches: PassageMatch[] = [];
  if (needle === "") return matches;
  let index = normalized.indexOf(needle);
  while (index !== -1 && matches.length < limit) {
    matches.push({ start: index, end: index + needle.length });
    index = normalized.indexOf(needle, index + needle.length);
  }
  return matches;
}

/**
 * Find `query` in the already-normalized page text `normalized`. Falls back to matching a prefix
 * of at least {@link PASSAGE_MIN_PREFIX} chars when the passage is long and not found in full.
 * `occurrence` picks the n-th match (0-based; the search in the PDF jumps to a given hit); the
 * prefix fallback only applies to the first occurrence.
 */
export function matchInNormalized(normalized: string, query: string, occurrence = 0): PassageMatch | null {
  const needle = normalizeText(query).text;
  if (needle === "") return null;
  if (occurrence > 0) return allMatchesInNormalized(normalized, needle, occurrence + 1).at(occurrence) ?? null;
  let index = normalized.indexOf(needle);
  let length = needle.length;
  if (index === -1 && needle.length >= PASSAGE_MIN_PREFIX) {
    index = normalized.indexOf(needle.slice(0, PASSAGE_MIN_PREFIX));
    length = PASSAGE_MIN_PREFIX;
  }
  if (index === -1) return null;
  return { start: index, end: index + length };
}

/**
 * Find `query` (its `occurrence`-th match, 0-based) in the raw page text (line breaks as `\n`).
 * Returns the match in normalized coordinates of `normalizeText(pageText)`, or `null`.
 */
export function findPassage(pageText: string, query: string, occurrence = 0): PassageMatch | null {
  return matchInNormalized(normalizeText(pageText).text, query, occurrence);
}
