/**
 * Graph colours from the theme tokens (sprint 5, slide 06). The DOM (capsule legend, sheet) uses
 * the CSS variables directly (`var(--color-type-method)`), so it follows the theme by itself. The
 * Cytoscape canvas cannot resolve `var()`: {@link readGraphPalette} reads the resolved token
 * values from `<html>` with `getComputedStyle`, and the adapter restyles the canvas with them
 * whenever the resolved theme changes (no layout run).
 *
 * Paper types and citation types without a token (admin-defined keys) keep the deterministic hex
 * palettes of `paper-type-colors.ts` / `citation-type-colors.ts`, carried in each element's
 * `data.color` by the mapping.
 */

import { TOKEN_PAPER_TYPES, paperTypeTokenColor } from "@/components/primitives/paper-type-tokens";
import { citationTypeColor } from "@/graph/citation-type-colors";
import { paperTypeColor } from "@/graph/paper-type-colors";

/** The CSS variable of each default citation type (`compares_against` is `--color-cite-compares`). */
export const CITATION_TYPE_TOKENS: Readonly<Record<string, string>> = {
  uses_data: "--color-cite-uses-data",
  uses_method: "--color-cite-uses-method",
  builds_on: "--color-cite-builds-on",
  compares_against: "--color-cite-compares",
  supports: "--color-cite-supports",
  contradicts: "--color-cite-contradicts",
  background: "--color-cite-background",
};

/** A CSS colour for a citation type in the DOM: its token, or the fallback palette colour. */
export function citationTypeCssColor(key: string): string {
  const token = CITATION_TYPE_TOKENS[key];
  return token !== undefined ? `var(${token})` : citationTypeColor(key);
}

/** A CSS colour for a paper type in the DOM (`null`: not classified yet). */
export function paperTypeCssColor(key: string | null | undefined): string {
  return key == null ? "var(--color-type-none)" : paperTypeTokenColor(key);
}

/** The colours the canvas needs, resolved for the current theme. */
export interface GraphPalette {
  /** Canvas background; also the gap ring around nodes and the outline of labels. */
  bg: string;
  ink: string;
  ink2: string;
  line: string;
  lineStrong: string;
  /** The centre's halo and links (`--color-accent-text`). */
  accent: string;
  /** Keyboard focus ring. */
  focus: string;
  /** Nodes without a type. */
  typeNone: string;
  /** Node fill per default paper type key. */
  types: Readonly<Record<string, string>>;
  /** Edge colour per default citation type key. */
  cites: Readonly<Record<string, string>>;
  /** Edges not classified yet. */
  unclassified: string;
  /** Label fonts (`--font-sans` for nodes, `--font-serif` for the centre). */
  fontSans: string;
  fontSerif: string;
}

/** Light-theme values of the tokens, used when a variable cannot be read (tests, no stylesheet). */
export const FALLBACK_PALETTE: GraphPalette = {
  bg: "#f7f5f0",
  ink: "#26221d",
  ink2: "#625b51",
  line: "#e4dfd5",
  lineStrong: "#d5cfc3",
  accent: "#2e6a57",
  focus: "#2e6a57",
  typeNone: "#a39b8e",
  types: Object.fromEntries(TOKEN_PAPER_TYPES.map((key) => [key, paperTypeColor(key)])),
  cites: Object.fromEntries(Object.keys(CITATION_TYPE_TOKENS).map((key) => [key, citationTypeColor(key)])),
  unclassified: "#d5cfc3",
  fontSans: 'system-ui, -apple-system, "Segoe UI", sans-serif',
  fontSerif: 'ui-serif, "New York", "Iowan Old Style", Charter, Georgia, serif',
};

/** Reads the resolved token values from `root` (default `<html>`); empty values fall back. */
export function readGraphPalette(root: Element | null = globalThis.document?.documentElement ?? null): GraphPalette {
  if (root === null || typeof getComputedStyle !== "function") return FALLBACK_PALETTE;
  const style = getComputedStyle(root);
  const read = (name: string, fallback: string): string => {
    const value = style.getPropertyValue(name).trim();
    return value === "" ? fallback : value;
  };
  return {
    bg: read("--color-bg", FALLBACK_PALETTE.bg),
    ink: read("--color-ink", FALLBACK_PALETTE.ink),
    ink2: read("--color-ink-2", FALLBACK_PALETTE.ink2),
    line: read("--color-line", FALLBACK_PALETTE.line),
    lineStrong: read("--color-line-strong", FALLBACK_PALETTE.lineStrong),
    accent: read("--color-accent-text", FALLBACK_PALETTE.accent),
    focus: read("--color-accent-text", FALLBACK_PALETTE.focus),
    typeNone: read("--color-type-none", FALLBACK_PALETTE.typeNone),
    types: Object.fromEntries(
      TOKEN_PAPER_TYPES.map((key) => [key, read(`--color-type-${key}`, FALLBACK_PALETTE.types[key] ?? paperTypeColor(key))]),
    ),
    cites: Object.fromEntries(
      Object.entries(CITATION_TYPE_TOKENS).map(([key, token]) => [key, read(token, FALLBACK_PALETTE.cites[key] ?? citationTypeColor(key))]),
    ),
    unclassified: read("--color-line-strong", FALLBACK_PALETTE.unclassified),
    fontSans: read("--font-sans", FALLBACK_PALETTE.fontSans),
    fontSerif: read("--font-serif", FALLBACK_PALETTE.fontSerif),
  };
}
