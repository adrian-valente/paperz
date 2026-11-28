/**
 * Grouped artifact rendering for the paper page (design §4.1, §6.4; planning T23): the API's
 * `artifacts_by_kind` (falling back to grouping the flat `artifacts` list client-side) is
 * rendered as sections in a fixed order — PDF, landing page, datasets, code, supplementary,
 * other — each with the existing `ArtifactLinks` row renderer. The grouping itself lives in
 * `artifact-groups.ts`.
 */

import { ArtifactLinks } from "@/components/papers/artifacts";
import { groupArtifacts } from "@/components/papers/artifact-groups";
import type { ArtifactOut } from "@/components/papers/use-papers";

export function GroupedArtifacts({
  artifacts,
  artifactsByKind,
}: {
  artifacts: ArtifactOut[] | null | undefined;
  artifactsByKind?: Record<string, ArtifactOut[]> | null;
}) {
  const groups = groupArtifacts(artifacts, artifactsByKind);
  if (groups.length === 0) {
    return <p className="text-sm text-muted-foreground">No artifacts yet.</p>;
  }
  return (
    <div className="flex flex-col gap-4">
      {groups.map((group) => (
        <div key={group.kind} className="flex flex-col gap-1.5">
          <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            {group.label}
          </h3>
          <ArtifactLinks artifacts={group.items} />
        </div>
      ))}
    </div>
  );
}
