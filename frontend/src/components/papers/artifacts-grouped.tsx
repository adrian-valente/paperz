/**
 * The Links & files row of the paper page (A3 Record group; design §4.1, §6.4; planning T23):
 * the paper's artifacts grouped by kind in a fixed order — PDF, landing page, datasets, code,
 * supplementary, other — from the API's `artifacts_by_kind` (falling back to grouping the flat
 * `artifacts` list client-side, `artifact-groups.ts`), then its external pages (DOI, arXiv,
 * PubMed, Semantic Scholar), and the PDF upload. An out-of-date artifact extraction shows its
 * reason and a re-run.
 */

import { ArtifactLinks } from "@/components/papers/artifacts";
import { groupArtifacts } from "@/components/papers/artifact-groups";
import { outputByName } from "@/components/papers/analysis";
import { ExternalIdLinks } from "@/components/papers/external-ids";
import { StaleOutputNote } from "@/components/papers/output-staleness";
import { PdfUpload } from "@/components/papers/pdf-upload";
import type { ArtifactOut, PaperDetail } from "@/components/papers/use-papers";
import type { ReactNode } from "react";

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5 border-t border-line py-2.5 first:border-t-0 first:pt-1">
      <h4 className="caps m-0">{title}</h4>
      {children}
    </section>
  );
}

export function GroupedArtifacts({
  artifacts,
  artifactsByKind,
}: {
  artifacts: ArtifactOut[] | null | undefined;
  artifactsByKind?: Record<string, ArtifactOut[]> | null;
}) {
  const groups = groupArtifacts(artifacts, artifactsByKind);
  if (groups.length === 0) {
    return <p className="py-1 text-[0.84375rem] text-ink-2">No artifacts yet.</p>;
  }
  return (
    <div className="flex flex-col">
      {groups.map((group) => (
        <Group key={group.kind} title={group.label}>
          <ArtifactLinks artifacts={group.items} />
        </Group>
      ))}
    </div>
  );
}

export function LinksPanel({ paper }: { paper: PaperDetail }) {
  return (
    <div data-testid="links-panel">
      <StaleOutputNote paperId={paper.id} output={outputByName(paper.analysis_outputs, "artifacts")} className="mb-2" />
      <GroupedArtifacts artifacts={paper.artifacts} artifactsByKind={paper.artifacts_by_kind} />
      <Group title="External pages">
        <ExternalIdLinks ids={paper.ids} />
      </Group>
      <Group title="Upload a PDF">
        <PdfUpload paperId={paper.id} />
      </Group>
    </div>
  );
}
