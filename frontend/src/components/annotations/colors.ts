/**
 * The annotation highlight palette (planning T47; `AnnotationColor` in
 * `backend/paperz/contracts/annotations.py`). The meaning of each color is the user's.
 *
 * Overlay boxes are drawn with inline `rgba` backgrounds (semi-transparent, so the text below
 * stays readable); swatches and rings use literal Tailwind classes so the build picks them up.
 */

import type { components } from "@/api/schema";

export type AnnotationColor = components["schemas"]["AnnotationColor"];

/** All palette colors, in display order. */
export const ANNOTATION_COLORS: readonly AnnotationColor[] = ["yellow", "green", "blue", "pink", "purple"];

/** Semi-transparent background of an overlay rect (yellow-400 / green-400 / … at 35%). */
export const COLOR_OVERLAY_BG: Record<AnnotationColor, string> = {
  yellow: "rgba(250, 204, 21, 0.35)",
  green: "rgba(74, 222, 128, 0.35)",
  blue: "rgba(96, 165, 250, 0.35)",
  pink: "rgba(244, 114, 182, 0.35)",
  purple: "rgba(192, 132, 252, 0.35)",
};

/** Swatch button fill in the popover / sidebar editor. */
export const COLOR_SWATCH_CLASS: Record<AnnotationColor, string> = {
  yellow: "bg-yellow-400",
  green: "bg-green-400",
  blue: "bg-blue-400",
  pink: "bg-pink-400",
  purple: "bg-purple-400",
};

/** Small dot shown next to a quote in lists. */
export const COLOR_DOT_CLASS: Record<AnnotationColor, string> = {
  yellow: "bg-yellow-400",
  green: "bg-green-400",
  blue: "bg-blue-400",
  pink: "bg-pink-400",
  purple: "bg-purple-400",
};

/** Ring around the selected annotation's overlay rects. */
export const COLOR_RING_CLASS: Record<AnnotationColor, string> = {
  yellow: "ring-yellow-500",
  green: "ring-green-500",
  blue: "ring-blue-500",
  pink: "ring-pink-500",
  purple: "ring-purple-500",
};
