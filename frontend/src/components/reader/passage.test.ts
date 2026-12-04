/**
 * Passage matching for reader deep links (`?page=N&q=…`, planning T43): normalization (lowercase,
 * whitespace collapse, dehyphenation at line breaks, soft hyphens), case-insensitive matching,
 * and the ≥40-char prefix fallback for long passages that are not found in full.
 */

import { findPassage, matchInNormalized, normalizeText, PASSAGE_MIN_PREFIX } from "@/components/reader/passage";

describe("normalizeText", () => {
  it("lowercases and collapses whitespace runs", () => {
    const { text, map } = normalizeText("Hello   World\n\nAgain\tHere");
    expect(text).toBe("hello world again here");
    expect(map).toHaveLength(text.length);
    expect(map[0]).toBe(0); // 'H'
    expect(map[6]).toBe(8); // 'W' after the collapsed whitespace run
  });

  it("dehyphenates a hyphen directly followed by a line break", () => {
    expect(normalizeText("an exam-\nple of text").text).toBe("an example of text");
    expect(normalizeText("exam-\r\nple").text).toBe("example");
  });

  it("keeps a hyphen that is not at a line break", () => {
    expect(normalizeText("well-known fact").text).toBe("well-known fact");
    expect(normalizeText("a - b").text).toBe("a - b");
  });

  it("drops soft hyphens", () => {
    expect(normalizeText("exam\u00ADple").text).toBe("example");
  });

  it("does not emit a leading space", () => {
    expect(normalizeText("   hello").text).toBe("hello");
  });
});

describe("findPassage", () => {
  const PAGE =
    "Attention Is All You Need.\n" +
    "We propose a new simple network architecture, the Trans-\n" +
    "former, based solely on attention mechanisms.\n" +
    "Experiments on two machine translation tasks show that these models are superior in quality.";

  it("finds a passage across a hyphenated line break, case-insensitively", () => {
    const match = findPassage(PAGE, "the transformer, based solely on attention");
    expect(match).not.toBeNull();
    const normalized = normalizeText(PAGE).text;
    expect(normalized.slice(match!.start, match!.end)).toBe("the transformer, based solely on attention");
  });

  it("finds a passage with different whitespace in the query", () => {
    const match = findPassage(PAGE, "experiments   on two\nmachine translation tasks");
    expect(match).not.toBeNull();
  });

  it("maps match offsets back to raw indices", () => {
    const { text, map } = normalizeText(PAGE);
    const match = findPassage(PAGE, "attention is all you need.");
    expect(match).not.toBeNull();
    expect(PAGE.slice(map.at(match!.start)!, map.at(match!.end - 1)! + 1).toLowerCase()).toBe(
      "attention is all you need.",
    );
    expect(text.slice(match!.start, match!.end)).toBe("attention is all you need.");
  });

  it("returns null when the passage is not on the page", () => {
    expect(findPassage(PAGE, "quantum entanglement of photons")).toBeNull();
  });

  it("returns null for an empty query", () => {
    expect(findPassage(PAGE, "   ")).toBeNull();
  });

  it("matches a ≥40-char prefix of a long passage that is not found in full", () => {
    // The page text is truncated relative to the (long) query: only the prefix is present.
    const longQuery =
      "Experiments on two machine translation tasks show that these models are superior in quality " +
      "while being more parallelizable and requiring significantly less time to train.";
    const truncatedPage =
      "Experiments on two machine translation tasks show that these models are superior in quality " +
      "while being more para…";
    expect(findPassage(truncatedPage, longQuery)).not.toBeNull();
    const match = findPassage(truncatedPage, longQuery)!;
    expect(match.end - match.start).toBe(PASSAGE_MIN_PREFIX);
  });

  it("does not use the prefix fallback for short passages", () => {
    expect(findPassage("short text here", "short text there and more words to miss")).toBeNull();
  });
});

describe("matchInNormalized", () => {
  it("matches the full needle first", () => {
    const normalized = normalizeText("the quick brown fox jumps over").text;
    expect(matchInNormalized(normalized, "brown fox")).toEqual({ start: 10, end: 19 });
  });
});
