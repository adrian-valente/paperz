/**
 * The list a paper page was opened from (sprint 5, J / K on the paper page).
 *
 * A list that links to paper pages (the library, search results, a paper's references) records
 * its paper ids in order, a short label and its own URL when the user opens one of them:
 *
 *   rememberPaperList({ ids: rows.map((row) => row.id), label: "Seeds", href: "/library" });
 *
 * The paper page then steps through that list with J (next) and K (previous), and its back link
 * reads "‹ <label>" and returns to `href`. Stored per tab in `sessionStorage`, so a reload keeps
 * it and other tabs keep their own; with no recorded list (a pasted URL), J / K do nothing and
 * the back link goes to the library. There is no on-screen previous / next control (design
 * decision of 2026-12-07); the shortcuts are listed in the keyboard help.
 */

import { useEffect } from "react";
import { useRouter, useRouterState } from "@tanstack/react-router";

export const PAPER_LIST_STORAGE_KEY = "paperz.paper-list.v1";
/** Longer lists keep their first ids only (the library is a few hundred papers). */
export const MAX_PAPER_LIST_IDS = 5000;

export interface PaperListContext {
  /** Paper ids in the order the list shows them. */
  ids: string[];
  /** What the back link says ("Seeds", "All papers", a label, "Search"). */
  label: string;
  /** Where the back link goes (path + query, e.g. "/library?seed=all"). */
  href: string;
}

function isContext(value: unknown): value is PaperListContext {
  if (typeof value !== "object" || value === null) return false;
  const record = value as Record<string, unknown>;
  return (
    Array.isArray(record.ids) &&
    record.ids.every((id) => typeof id === "string") &&
    typeof record.label === "string" &&
    typeof record.href === "string" &&
    // A path of this app only (not "//host" or another origin).
    record.href.startsWith("/") &&
    !record.href.startsWith("//")
  );
}

/** Records the list the user is about to open a paper from. */
export function rememberPaperList(context: PaperListContext): void {
  const value: PaperListContext = { ...context, ids: context.ids.slice(0, MAX_PAPER_LIST_IDS) };
  try {
    window.sessionStorage.setItem(PAPER_LIST_STORAGE_KEY, JSON.stringify(value));
  } catch {
    // Storage unavailable (privacy mode, quota): J / K simply stay inactive.
  }
}

/** True when a click lands on a link to a paper: its page or its reader (`/papers/<id>…`). */
export function isPaperLinkTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest("a[href^='/papers/']") !== null;
}

/**
 * The `onClickCapture` of a list that links to papers: records the list (built when the click
 * happens, so it holds what is loaded then) before the link navigates. Clicks elsewhere in the
 * list (filters, "Center here", upload buttons) record nothing.
 */
export function rememberOnPaperLinkClick(
  getContext: () => PaperListContext,
): (event: { target: EventTarget | null }) => void {
  return (event) => {
    if (isPaperLinkTarget(event.target)) rememberPaperList(getContext());
  };
}

/** The current location as the back link's `href` (path + query + hash). */
export function useCurrentHref(): string {
  return useRouterState({ select: (s) => s.location.href });
}

/** The recorded list, or null. */
export function readPaperListContext(): PaperListContext | null {
  try {
    const raw = window.sessionStorage.getItem(PAPER_LIST_STORAGE_KEY);
    const parsed: unknown = raw === null ? null : JSON.parse(raw);
    return isContext(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

/** The id `delta` steps from `paperId` in the list, or null (not in the list, or at an end). */
export function adjacentPaperId(
  context: PaperListContext | null,
  paperId: string,
  delta: 1 | -1,
): string | null {
  if (context === null) return null;
  const index = context.ids.indexOf(paperId);
  if (index === -1) return null;
  return context.ids[index + delta] ?? null;
}

/** True when a key press belongs to a text field, a menu or another widget, not to the page. */
function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (target.closest("input, textarea, select, [role='menu'], [role='listbox'], [role='dialog']") !== null) {
    return true;
  }
  return false;
}

/**
 * J / K on the paper page: the next / previous paper of the recorded list. Ignored while typing,
 * with a modifier, inside menus and dialogs, and when the paper is not in the recorded list.
 */
export function usePaperListKeys(paperId: string): void {
  const router = useRouter();
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.defaultPrevented || event.repeat) return;
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      const key = event.key.toLowerCase();
      if (key !== "j" && key !== "k") return;
      if (isTypingTarget(event.target)) return;
      const next = adjacentPaperId(readPaperListContext(), paperId, key === "j" ? 1 : -1);
      if (next === null) return;
      event.preventDefault();
      void router.navigate({ to: "/papers/$paperId", params: { paperId: next } });
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [paperId, router]);
}
