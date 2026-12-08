/**
 * The annotation highlight palette (planning T47; `AnnotationColor` in
 * `backend/paperz/contracts/annotations.py`). The meaning of each color is the user's.
 *
 * Sprint 5: the deck's highlight swatches (`--color-hl-*`, light and dark) for everything drawn on
 * the interface (swatches, dots, the margin's colour ticks and card bars). On the PDF page, which
 * stays paper in both themes, the highlights use the light swatches at full strength and multiply
 * over the page (`reader.css`), so the ink under them stays black. The contract's purple has no
 * deck swatch: the theme adds one in the same muted family (`--color-hl-purple`).
 */

import type { components } from "@/api/schema";

export type AnnotationColor = components["schemas"]["AnnotationColor"];

/** All palette colors, in display order. */
export const ANNOTATION_COLORS: readonly AnnotationColor[] = ["yellow", "green", "blue", "pink", "purple"];

/** Highlight fill on the PDF page (the light swatches; the layer multiplies over the page). */
export const COLOR_OVERLAY_BG: Record<AnnotationColor, string> = {
  yellow: "rgb(243, 211, 107)",
  green: "rgb(168, 213, 177)",
  blue: "rgb(169, 198, 232)",
  pink: "rgb(234, 178, 195)",
  purple: "rgb(205, 180, 228)",
};

/** Swatch button fill in the popover and the note editor (the theme's swatches). */
export const COLOR_SWATCH_CLASS: Record<AnnotationColor, string> = {
  yellow: "bg-hl-yellow",
  green: "bg-hl-green",
  blue: "bg-hl-blue",
  pink: "bg-hl-pink",
  purple: "bg-hl-purple",
};

/** Small dot shown next to a quote in lists (also the paper page's Annotations section). */
export const COLOR_DOT_CLASS: Record<AnnotationColor, string> = COLOR_SWATCH_CLASS;

/** The colour as a CSS value, for bars and ticks drawn with inline styles (themed). */
export const COLOR_VAR: Record<AnnotationColor, string> = {
  yellow: "var(--color-hl-yellow)",
  green: "var(--color-hl-green)",
  blue: "var(--color-hl-blue)",
  pink: "var(--color-hl-pink)",
  purple: "var(--color-hl-purple)",
};

/** Ring around the selected annotation's highlight on the page (a deeper tone of the swatch). */
export const COLOR_RING_CLASS: Record<AnnotationColor, string> = {
  yellow: "ring-[#c29a22]",
  green: "ring-[#4f9a66]",
  blue: "ring-[#4f7fb8]",
  pink: "ring-[#c0607f]",
  purple: "ring-[#8a68b0]",
};
