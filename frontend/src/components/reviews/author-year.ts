/**
 * Author–year citations for review pages (A7, slide 09): `[@olovsson2005selective]` reads
 * "Olovsson et al., 2005" instead of the raw key. Pure helpers, unit-tested.
 *
 * - One author: "Smith, 2019"; two: "Smith and Jones, 2019"; more: "Smith et al., 2019"; no
 *   year: "n.d."; no author: the first words of the title in quotes.
 * - Two different papers of the page that would read the same get a letter after the year
 *   ("Smith et al., 2019a", "…2019b"), in citation-key order, so every citation is unambiguous.
 * - A key no paper of the label resolves still reads as a name and a year when it follows the
 *   backend's `surnameYearFirstword` pattern (`pipeline/citation_keys.py`): "Olovsson, 2005".
 */

import type { PaperListItem } from "@/components/reviews/citations";

/** The surname of a display name: the part before a comma, else the last word. */
export function surnameOf(name: string): string {
  const trimmed = name.trim();
  if (trimmed === "") return "";
  if (trimmed.includes(",")) return trimmed.slice(0, trimmed.indexOf(",")).trim();
  const words = trimmed.split(/\s+/);
  return words[words.length - 1] ?? "";
}

/** "Smith", "Smith and Jones", "Smith et al.", or null without any usable author name. */
export function authorPart(authors: readonly { name: string }[]): string | null {
  const surnames = authors.map((author) => surnameOf(author.name)).filter((surname) => surname !== "");
  const [first, second] = surnames;
  if (first === undefined) return null;
  if (second === undefined) return first;
  if (surnames.length === 2) return `${first} and ${second}`;
  return `${first} et al.`;
}

/** The first words of a title, quoted, for a paper without authors. */
function titleStub(title: string | null | undefined): string {
  const words = (title ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "Untitled";
  const stub = words.slice(0, 3).join(" ");
  return `“${stub}${words.length > 3 ? "…" : ""}”`;
}

/** "Devlin et al., 2019" (plus the disambiguating `suffix` letter). */
export function citationLabel(
  paper: Pick<PaperListItem, "authors" | "year" | "title">,
  suffix = "",
): string {
  const who = authorPart(paper.authors) ?? titleStub(paper.title);
  return `${who}, ${paper.year ?? "n.d."}${suffix}`;
}

/**
 * The label of every paper of the lookup, keyed by citation key: papers that would read the
 * same get "a", "b", … after the year, in citation-key order.
 */
export function citationLabels(papers: ReadonlyMap<string, PaperListItem>): Map<string, string> {
  const groups = new Map<string, { key: string; paperId: string }[]>();
  for (const [key, paper] of papers) {
    const base = citationLabel(paper);
    const group = groups.get(base) ?? [];
    group.push({ key, paperId: paper.id });
    groups.set(base, group);
  }
  const labels = new Map<string, string>();
  for (const [base, entries] of groups) {
    const distinct = [...new Set(entries.map((entry) => entry.paperId))].sort((a, b) => {
      const keyOf = (id: string) => entries.find((entry) => entry.paperId === id)?.key ?? "";
      return keyOf(a).localeCompare(keyOf(b));
    });
    for (const entry of entries) {
      if (distinct.length < 2) {
        labels.set(entry.key, base);
        continue;
      }
      const paper = papers.get(entry.key);
      const letter = String.fromCharCode(97 + Math.min(distinct.indexOf(entry.paperId), 25));
      labels.set(entry.key, paper === undefined ? base : citationLabel(paper, letter));
    }
  }
  return labels;
}

export interface ParsedCitationKey {
  /** Lowercase, ASCII-folded surname as stored in the key ("olovsson"). */
  surname: string;
  year: number;
}

/** `olovsson2005selective` → { surname: "olovsson", year: 2005 }; null for other shapes. */
export function parseCitationKey(key: string): ParsedCitationKey | null {
  const match = /^([a-z][a-z0-9]*?)(\d{4})[a-z0-9]*$/.exec(key);
  if (match === null) return null;
  const surname = match[1] ?? "";
  if (surname === "anon") return null;
  return { surname, year: Number(match[2]) };
}

/** The readable form of a key no paper resolves: "Olovsson, 2005", or the key itself. */
export function unresolvedCitationLabel(key: string): string {
  const parsed = parseCitationKey(key);
  if (parsed === null) return key;
  return `${parsed.surname.charAt(0).toUpperCase()}${parsed.surname.slice(1)}, ${parsed.year}`;
}
