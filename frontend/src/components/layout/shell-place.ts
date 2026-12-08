/**
 * Which sidebar entry is "here" (A1: the active entry is highlighted from the current URL).
 * Library presets follow the URL contract: `/library` (All papers), `/library?seed=seed`
 * (Seeds), `/library?seed=explored` (Explored), `/library?label_id=<id>` (that label), and
 * `/needs-pdf`. A label's page highlights that label in its pool (slide 09), All labels the
 * overview. On a paper (and in its reader) the entry is the list the paper was opened from
 * (slide 04 keeps "All papers" raised), recorded by `rememberPaperList`; All papers without one.
 */

import { useRouterState } from "@tanstack/react-router";
import { useMemo } from "react";

import { readPaperListContext } from "@/components/papers/paper-list-context";

export type ShellPlace =
  | "all"
  | "seeds"
  | "explored"
  | "needs-pdf"
  | "label"
  | "labels"
  | "graph"
  | "activity"
  | "settings"
  | "search"
  | null;

export interface ShellLocation {
  place: ShellPlace;
  /** The label filtered on (`label`), or whose page is open (`labels`). */
  labelId: string | null;
}

const LABEL_PATH = /^\/labels\/([^/]+)\/?$/;

export function shellLocation(pathname: string, search: Record<string, unknown>): ShellLocation {
  if (pathname === "/library") {
    const labelId = typeof search.label_id === "string" && search.label_id !== "" ? search.label_id : null;
    if (labelId !== null) return { place: "label", labelId };
    if (search.seed === "seed") return { place: "seeds", labelId: null };
    if (search.seed === "explored") return { place: "explored", labelId: null };
    return { place: "all", labelId: null };
  }
  if (pathname === "/needs-pdf") return { place: "needs-pdf", labelId: null };
  if (pathname === "/labels") return { place: "labels", labelId: null };
  // A label's page (slide 09): the label itself is here in the sidebar, in its pool.
  const labelPage = LABEL_PATH.exec(pathname);
  if (labelPage !== null) return { place: "labels", labelId: decodeURIComponent(labelPage[1] ?? "") };
  if (pathname === "/graph") return { place: "graph", labelId: null };
  if (pathname === "/queue") return { place: "activity", labelId: null };
  if (pathname === "/settings" || pathname.startsWith("/admin/")) return { place: "settings", labelId: null };
  if (pathname === "/search") return { place: "search", labelId: null };
  return { place: null, labelId: null };
}

const PAPER_PATH = /^\/papers\/([^/]+)(?:\/read)?$/;

/** The place of the list paper `paperId` was opened from: the recorded list's own place when the
 * paper is in it (a list opened from another paper's references has none), else All papers. */
export function paperListLocation(paperId: string): ShellLocation {
  const context = readPaperListContext();
  if (context === null || !context.ids.includes(paperId)) return { place: "all", labelId: null };
  const url = new URL(context.href, "http://paperz.invalid");
  if (PAPER_PATH.test(url.pathname)) return { place: null, labelId: null };
  return shellLocation(url.pathname, Object.fromEntries(url.searchParams));
}

export function useShellLocation(): ShellLocation {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const search = useRouterState({ select: (s) => s.location.search }) as Record<string, unknown>;
  // The recorded list is read once per page (it is written just before the paper opens).
  return useMemo(() => {
    const paper = PAPER_PATH.exec(pathname);
    return paper !== null ? paperListLocation(decodeURIComponent(paper[1] ?? "")) : shellLocation(pathname, search);
  }, [pathname, search]);
}
