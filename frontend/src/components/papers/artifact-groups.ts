/**
 * Pure artifact grouping for the paper page (design §4.1); kept out of `artifacts-grouped.tsx`
 * so that file only exports components.
 */

import type { ArtifactKind, ArtifactOut } from "@/components/papers/use-papers";

export interface ArtifactGroup {
  kind: ArtifactKind;
  label: string;
  items: ArtifactOut[];
}

/** Display order and headings of the artifact groups. */
export const ARTIFACT_GROUPS: readonly { kind: ArtifactKind; label: string }[] = [
  { kind: "pdf", label: "PDF" },
  { kind: "landing_url", label: "Landing page" },
  { kind: "dataset", label: "Datasets" },
  { kind: "code", label: "Code" },
  { kind: "supplementary", label: "Supplementary material" },
  { kind: "other", label: "Other" },
];

/** Group artifacts by kind, in `ARTIFACT_GROUPS` order, dropping empty groups. */
export function groupArtifacts(
  artifacts: ArtifactOut[] | null | undefined,
  artifactsByKind?: Record<string, ArtifactOut[]> | null,
): ArtifactGroup[] {
  const hasServerGroups = artifactsByKind != null && Object.keys(artifactsByKind).length > 0;
  const byKind: Record<string, ArtifactOut[]> = hasServerGroups
    ? (artifactsByKind as Record<string, ArtifactOut[]>)
    : {};
  if (!hasServerGroups) {
    for (const artifact of artifacts ?? []) {
      (byKind[artifact.kind] ??= []).push(artifact);
    }
  }
  return ARTIFACT_GROUPS.filter((group) => (byKind[group.kind]?.length ?? 0) > 0).map(
    (group) => ({ ...group, items: byKind[group.kind] ?? [] }),
  );
}
