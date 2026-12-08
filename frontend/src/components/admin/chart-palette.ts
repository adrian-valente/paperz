/**
 * Colours of the usage charts, from the theme tokens (sprint 5; as the graph does,
 * `graph/graph-palette.ts`). Recharts draws SVG with colour attributes, which cannot resolve
 * `var()`: {@link readChartPalette} reads the resolved token values from `<html>`, and
 * {@link useChartPalette} reads them again whenever the resolved theme changes. The series cycle
 * through the paper-type colours, which are legible on both themes' surfaces.
 */

import { useMemo } from "react";

import { useTheme, type ResolvedTheme } from "@/lib/theme";

export interface ChartPalette {
  ink: string;
  ink2: string;
  line: string;
  /** The tooltip's fill and the hover band behind a bar. */
  popover: string;
  hover: string;
  /** Single-series charts (by day). */
  accent: string;
  /** One colour per bar of the categorical charts (by task, by model), cycled. */
  series: readonly string[];
  fontSans: string;
  fontMono: string;
}

const SERIES_TOKENS = [
  "--color-type-method",
  "--color-type-observation",
  "--color-type-theory",
  "--color-type-review",
  "--color-type-experiment",
  "--color-type-proof",
  "--color-type-opinion",
] as const;

/** The token values, used when a variable cannot be read (tests, no stylesheet). */
export const FALLBACK_CHART_PALETTES: Readonly<Record<ResolvedTheme, ChartPalette>> = {
  light: {
    ink: "#26221d",
    ink2: "#625b51",
    line: "#e4dfd5",
    popover: "#ffffff",
    hover: "#f3f0ea",
    accent: "#2e6a57",
    series: ["#3f6a93", "#2d7a7d", "#7b5a93", "#9c6a1a", "#a0496e", "#66762c", "#a9533d"],
    fontSans: 'system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif',
    fontMono: 'ui-monospace, "SF Mono", Menlo, Consolas, monospace',
  },
  dark: {
    ink: "#eee9e0",
    ink2: "#b0a898",
    line: "#36322c",
    popover: "#312e28",
    hover: "#2e2b26",
    accent: "#86cdb0",
    series: ["#8db3da", "#7fc9c9", "#c3a5da", "#e0b567", "#e39bbc", "#b5c67a", "#e79d87"],
    fontSans: 'system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif',
    fontMono: 'ui-monospace, "SF Mono", Menlo, Consolas, monospace',
  },
};

/** Reads the resolved token values from `root` (default `<html>`); empty values fall back. */
export function readChartPalette(
  theme: ResolvedTheme,
  root: Element | null = globalThis.document?.documentElement ?? null,
): ChartPalette {
  const fallback = FALLBACK_CHART_PALETTES[theme];
  if (root === null || typeof getComputedStyle !== "function") return fallback;
  // The class lags the resolved theme (never in practice): the fallback has the same values.
  if (root.classList.contains("dark") !== (theme === "dark")) return fallback;
  const style = getComputedStyle(root);
  const read = (name: string, otherwise: string): string => {
    const value = style.getPropertyValue(name).trim();
    return value === "" ? otherwise : value;
  };
  return {
    ink: read("--color-ink", fallback.ink),
    ink2: read("--color-ink-2", fallback.ink2),
    line: read("--color-line", fallback.line),
    popover: read("--popover", fallback.popover),
    hover: read("--color-surface-2", fallback.hover),
    accent: read("--color-accent-text", fallback.accent),
    series: SERIES_TOKENS.map((token, index) => read(token, fallback.series[index] ?? fallback.accent)),
    fontSans: read("--font-sans", fallback.fontSans),
    fontMono: read("--font-mono", fallback.fontMono),
  };
}

/** The chart colours of the current theme; re-read when the resolved theme changes (the theme
 * store applies the `dark` class before React renders the change). */
export function useChartPalette(): ChartPalette {
  const { resolved } = useTheme();
  return useMemo(() => readChartPalette(resolved), [resolved]);
}
