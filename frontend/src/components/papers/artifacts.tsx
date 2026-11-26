/**
 * Artifact links for the paper page (design §4.1): landing pages open externally; stored files
 * (PDFs found by the pipeline or uploaded by a user) are downloaded from the files route, which
 * serves them by artifact id (`/api/v1/files/{id}`, T5).
 */

import { DownloadIcon, ExternalLinkIcon, FileTextIcon } from "lucide-react";

import type { ArtifactOut } from "@/components/papers/use-papers";
import { artifactHref, artifactLabel, sourceLabel } from "@/components/papers/meta";

export function ArtifactLinks({ artifacts }: { artifacts: ArtifactOut[] }) {
  if (artifacts.length === 0) {
    return <p className="text-sm text-muted-foreground">No artifacts yet.</p>;
  }
  return (
    <ul className="flex flex-col gap-1.5">
      {artifacts.map((artifact) => {
        const href = artifactHref(artifact);
        const source = sourceLabel(artifact.source);
        return (
          <li key={artifact.id} className="flex items-center gap-2 text-sm">
            {artifact.kind === "pdf" ? (
              <FileTextIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            ) : (
              <ExternalLinkIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            )}
            {href === null ? (
              <span>{artifactLabel(artifact)}</span>
            ) : (
              <a
                href={href}
                target={artifact.url != null ? "_blank" : undefined}
                rel={artifact.url != null ? "noreferrer" : undefined}
                download={artifact.kind === "pdf" && artifact.storage_key != null ? "" : undefined}
                className="inline-flex items-center gap-1 underline underline-offset-2 hover:text-foreground"
              >
                {artifactLabel(artifact)}
                {artifact.kind === "pdf" && artifact.storage_key != null && (
                  <DownloadIcon className="size-3.5 text-muted-foreground" aria-hidden />
                )}
              </a>
            )}
            {artifact.sha256 != null && (
              <code className="text-xs text-muted-foreground" title={`sha256 ${artifact.sha256}`}>
                {artifact.sha256.slice(0, 12)}…
              </code>
            )}
            {source !== null && <span className="text-xs text-muted-foreground">· {source}</span>}
          </li>
        );
      })}
    </ul>
  );
}
