/**
 * The live analysis sub-step of the papers in a reading list ("Analyzing · summary", slide 02).
 * `GET /papers` rows carry the paper status only; the sub-step arrives on the SSE stream as
 * `analysis.substep` events. `LiveSubstepFeed` listens to the app's one stream (opened by the root
 * layout, shared through `useLiveEvent`) while the list is shown and writes into a small store;
 * each row reads its own paper's sub-step with `useLiveSubstep`, so an event re-renders that row
 * only.
 */

import { useCallback, useSyncExternalStore } from "react";

import { useLiveEvent } from "@/components/layout/live-events";
import type { PaperzEvent } from "@/lib/events";

type Listener = () => void;

const substeps = new Map<string, string>();
const listeners = new Set<Listener>();

function emit(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Applies one stream event to the store: a sub-step starts, or the paper's status moved on. */
export function applySubstepEvent(event: PaperzEvent): void {
  if (event.type === "analysis.substep") {
    if (substeps.get(event.paper_id) === event.substep) return;
    substeps.set(event.paper_id, event.substep);
    emit();
  } else if (event.type === "paper.status" && substeps.has(event.paper_id)) {
    substeps.delete(event.paper_id);
    emit();
  }
}

/** Test helper: forget every recorded sub-step. */
export function resetLiveSubsteps(): void {
  substeps.clear();
  emit();
}

/** The current analysis sub-step of a paper (`summarize`, `classify_citations`…), or null. */
export function useLiveSubstep(paperId: string): string | null {
  const getSnapshot = useCallback(() => substeps.get(paperId) ?? null, [paperId]);
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** Renders nothing; keeps the store fed from the shared stream while it is mounted. */
export function LiveSubstepFeed() {
  useLiveEvent(applySubstepEvent);
  return null;
}

const SUBSTEP_NOUNS: Record<string, string> = {
  classify_type: "type",
  summarize: "summary",
  label: "labels",
  check_references: "references",
  classify_citations: "citations",
  extract_artifacts: "artifacts",
  embed: "embeddings",
};

/** The sub-step as the deck's short noun: `summarize` → "summary". */
export function substepNoun(substep: string): string {
  return SUBSTEP_NOUNS[substep] ?? substep.replace(/_/g, " ");
}
