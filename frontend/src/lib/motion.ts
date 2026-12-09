/**
 * Motion tokens (slide 12 of the Reading Room deck, docs/design/2026-12-07-reading-room/) for
 * code that animates from JavaScript (WAAPI, FLIP). CSS uses the same values through `index.css`:
 * `duration-(--duration-unfold) ease-out`.
 *
 * Rules: only `transform` and `opacity` animate; shadows never animate; under
 * `prefers-reduced-motion: reduce` nothing travels or scales, every move becomes a 120 ms
 * cross-fade (`motionDuration()` and `prefersReducedMotion()` below).
 */

import { useSyncExternalStore } from "react";

/** Durations in milliseconds. */
export const DURATION = {
  /** Hover, press, focus ring, live status slot, every reduced-motion fade. */
  fast: 120,
  /** Popovers, menus, hover cards (in); disclosure collapse. */
  base: 180,
  /** Disclosure unfold (FLIP), graph sheet. */
  unfold: 240,
  /** Page cross-fade + rise; sidebar to rail. */
  page: 200,
  /** Popovers and sheets (out). */
  exit: 120,
} as const;

export type MotionDuration = keyof typeof DURATION;

export const EASING = {
  /** Every entrance and FLIP move. */
  out: "cubic-bezier(0.22, 0.8, 0.24, 1)",
  inOut: "cubic-bezier(0.45, 0, 0.25, 1)",
  /** Reduced-motion cross-fades. */
  linear: "linear",
} as const;

/** Distances of the signature moves, in px (content rises while it fades in). */
export const DISTANCE = {
  unfoldRise: 6,
  pageRise: 8,
  sheetSlide: 24,
} as const;

/** Popovers, menus and sheets grow from 0.97. */
export const LIFT_SCALE = 0.97;

const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)";

/** True when the user asked the system to reduce motion (false where `matchMedia` is missing). */
export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return window.matchMedia(REDUCED_MOTION_QUERY).matches;
}

/** The duration to use for a move: the token, or the short cross-fade under reduced motion. */
export function motionDuration(kind: MotionDuration, reduced = prefersReducedMotion()): number {
  return reduced ? DURATION.fast : DURATION[kind];
}

function subscribeReducedMotion(onChange: () => void): () => void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => {};
  const query = window.matchMedia(REDUCED_MOTION_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

/** `prefersReducedMotion()` as a hook that re-renders when the system setting changes. */
export function useReducedMotion(): boolean {
  return useSyncExternalStore(subscribeReducedMotion, prefersReducedMotion, () => false);
}
