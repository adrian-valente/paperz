/**
 * Artifact links of the Links & files row (design §4.1): landing pages, datasets and code open
 * externally; stored files (PDFs found by the pipeline or uploaded by a user) are downloaded from
 * the files route, which serves them by artifact id (`/api/v1/files/{id}`, T5). Each row names
 * the source that supplied the link and, for stored files, the start of the sha256.
 */

import { DownloadIcon, ExternalLinkIcon, FileTextIcon } from "lucide-react";

import type { ArtifactOut } from "@/components/papers/use-papers";
import { artifactHref, artifactLabel, sourceLabel } from "@/components/papers/meta";
import { LINK } from "@/components/papers/paper-ui";

export function ArtifactLinks({ artifacts }: { artifacts: ArtifactOut[] }) {
  if (artifacts.length === 0) {
    return <p className="text-[0.84375rem] text-ink-2">No artifacts yet.</p>;
  }
  return (
    <ul className="flex flex-col gap-1">
      {artifacts.map((artifact) => {
        const href = artifactHref(artifact);
        const source = sourceLabel(artifact.source);
        const stored = artifact.kind === "pdf" && artifact.storage_key != null;
        return (
          <li key={artifact.id} className="flex min-w-0 items-center gap-2 text-[0.84375rem]">
            {artifact.kind === "pdf" ? (
              <FileTextIcon className="size-3.5 shrink-0 text-ink-2" aria-hidden />
            ) : (
              <ExternalLinkIcon className="size-3.5 shrink-0 text-ink-2" aria-hidden />
            )}
            {href === null ? (
              <span className="truncate">{artifactLabel(artifact)}</span>
            ) : (
              <a
                href={href}
                target={artifact.url != null ? "_blank" : undefined}
                rel={artifact.url != null ? "noreferrer" : undefined}
                download={stored ? "" : undefined}
                title={artifact.url ?? undefined}
                className={`${LINK} inline-flex min-w-0 items-center gap-1 truncate`}
              >
                {artifactLabel(artifact)}
                {stored && <DownloadIcon className="size-3.5 shrink-0" aria-hidden />}
              </a>
            )}
            {artifact.sha256 != null && (
              <code className="shrink-0 font-mono text-[0.71875rem] text-ink-2" title={`sha256 ${artifact.sha256}`}>
                {artifact.sha256.slice(0, 12)}…
              </code>
            )}
            {source !== null && <span className="shrink-0 text-xs text-ink-2">· {source}</span>}
          </li>
        );
      })}
    </ul>
  );
}
