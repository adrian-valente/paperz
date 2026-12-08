/**
 * Paper-type colours from the theme tokens (`--color-type-*`, light and dark) and the short
 * type word of the deck ("Method", not "Method / tool / algorithm"). Admin-defined custom types
 * have no token: they fall back to the deterministic palette of `paper-type-colors.ts`.
 *
 * Canvas code (Cytoscape) cannot read CSS variables from a style string: resolve them with
 * `getComputedStyle(document.documentElement).getPropertyValue("--color-type-method")`.
 */

import { paperTypeColor, paperTypeLabel } from "@/components/papers/paper-type-colors";

/** The seven paper types that have a colour token. */
export const TOKEN_PAPER_TYPES = [
  "method",
  "theory",
  "proof",
  "review",
  "opinion",
  "observation",
  "experiment",
] as const;

const TOKEN_KEYS: ReadonlySet<string> = new Set(TOKEN_PAPER_TYPES);

/** A CSS colour for a paper-type key: its token variable, or the fallback palette colour. */
export function paperTypeTokenColor(key: string): string {
  return TOKEN_KEYS.has(key) ? `var(--color-type-${key})` : paperTypeColor(key);
}

/** The type's word: the API name up to " / " ("Observation / new data" → "Observation"). */
export function shortPaperTypeLabel(key: string, name?: string | null): string {
  const label = paperTypeLabel(key, name);
  const [head] = label.split(" / ");
  return head === undefined || head === "" ? label : head;
}
