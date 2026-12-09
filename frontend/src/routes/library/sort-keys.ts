/**
 * Sort keys of the library's orders (follow-up S1) and of the paper page's reference lists: the
 * family name in an author name, the first author of a reference as the paper wrote it
 * ("A. Radford, J. W. Kim et al."), the letter heading of a title or a name, and the
 * comparison of two keys.
 *
 * They mirror the API's rules (`paperz.library.sort`), so the headings the library draws over
 * the server's order, and the order of the reference lists (sorted here, all rows loaded),
 * agree with it:
 * - text compares case-insensitively, accents only breaking ties (ICU's root order, which both
 *   `Intl.Collator` and the database's `und-x-icu` collation implement);
 * - a key that does not start with a Latin letter (digits, punctuation, other scripts) sorts
 *   after Z, under the "#" heading; a missing key sorts last;
 * - the family name is the part of the name before a comma, else its last word, without
 *   leading or trailing punctuation ("J. W." → "W"); particles ("van", "de") are not handled.
 */

const COLLATOR = new Intl.Collator("en", { usage: "sort", sensitivity: "variant" });

const EDGE_PUNCTUATION = /^[\p{P}\p{S}]+|[\p{P}\p{S}]+$/gu;
/** One initial: "A", "A.", "J.-W." pieces. */
const INITIAL = /^(?:\p{Lu}\.?-?){1,2}$/u;
/** A run of initials: "A.", "J. W.", "JW", "J.-W.". */
const INITIALS = /^(?:\p{Lu}\.?[\s-]*)+$/u;
/** "et al." and anything after it. */
const ET_AL = /(?:^|,\s*|\s+)et\.?\s+al\b.*$/iu;
/** Separators between the authors of a written-out list. */
const AUTHOR_SEPARATORS = /\s*(?:[;,&]|\band\b)\s*/iu;

/** Latin letters that do not decompose to a base letter (`normalize("NFKD")` leaves them). */
const LETTER_EQUIVALENTS: Readonly<Record<string, string>> = {
  æ: "a",
  œ: "o",
  ø: "o",
  ß: "s",
  đ: "d",
  ð: "d",
  ł: "l",
  ħ: "h",
  ı: "i",
  ŋ: "n",
  ŧ: "t",
};

/** The family name in one author name ("Jacob Devlin", "Devlin, Jacob" → "Devlin"), or null. */
export function familyName(name: string | null | undefined): string | null {
  const trimmed = (name ?? "").trim();
  const comma = trimmed.indexOf(",");
  const surname = comma > 0 ? trimmed.slice(0, comma) : (trimmed.split(/\s+/).pop() ?? "");
  const family = surname.trim().replace(EDGE_PUNCTUATION, "");
  return family === "" ? null : family;
}

/**
 * The first author's family name in an author list as a paper wrote it: the display form of
 * unresolved references ("A. Radford, J. W. Kim et al." → "Radford"), and the usual written
 * forms ("Radford, A., Kim, J. W.", "Radford A, Kim JW", "Alec Radford and Jong Wook Kim").
 * Null when no author is written ("et al." alone, empty).
 */
export function firstWrittenAuthorFamily(written: string | null | undefined): string | null {
  const list = (written ?? "").trim().replace(ET_AL, "");
  const parts = list
    .split(AUTHOR_SEPARATORS)
    .map((part) => part.trim())
    .filter((part) => part !== "");
  const [first, second] = parts;
  if (first === undefined) return null;
  // "Radford, A." — family name, comma, initials.
  if (!/\s/u.test(first) && second !== undefined && INITIALS.test(second)) return familyName(first);
  // "Radford A" / "Kim J.W." — family name, then the initials (Vancouver style).
  const words = first.split(/\s+/u);
  const last = words[words.length - 1] ?? "";
  if (words.length >= 2 && INITIAL.test(last) && !INITIAL.test(words[0] ?? "")) {
    return familyName(words.slice(0, -1).join(" "));
  }
  return familyName(first);
}

/** A text's sort key: trimmed, lower-cased; null when empty. */
function sortText(text: string | null | undefined): string | null {
  const trimmed = (text ?? "").trim().toLowerCase();
  return trimmed === "" ? null : trimmed;
}

/** The letter heading of a title or a name: "A" to "Z" (accents and case ignored), else "#". */
export function letterGroup(text: string | null | undefined): string {
  const first = Array.from((text ?? "").trim())[0];
  if (first === undefined) return "#";
  const lower = first.toLowerCase();
  const base = LETTER_EQUIVALENTS[lower] ?? lower.normalize("NFKD").replace(/\p{M}/gu, "").charAt(0);
  return /^[a-z]$/.test(base) ? base.toUpperCase() : "#";
}

/** Orders two texts as the API does: Latin initials A to Z, then the others, missing last. */
export function compareSortText(a: string | null | undefined, b: string | null | undefined): number {
  const left = sortText(a);
  const right = sortText(b);
  if (left === null || right === null) return left === right ? 0 : left === null ? 1 : -1;
  const leftOther = letterGroup(left) === "#";
  const rightOther = letterGroup(right) === "#";
  if (leftOther !== rightOther) return leftOther ? 1 : -1;
  return COLLATOR.compare(left, right);
}

/** What the "First author (A–Z)" orders compare: the family name, then the title. */
export interface AuthorSortKey {
  family: string | null;
  title: string | null;
}

/** By family name (no author last), then title (no title last). */
export function compareByAuthor(a: AuthorSortKey, b: AuthorSortKey): number {
  return compareSortText(a.family, b.family) || compareSortText(a.title, b.title);
}
