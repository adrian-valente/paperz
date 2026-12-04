/**
 * Which PDF the reader opens for a paper, and its file URL (planning T43; T47 switches to
 * T40's `PaperDetail.reader`).
 *
 * `PaperDetail.reader` (`{artifact_id, mime, page_count}`, the stored PDF the reader opens) wins
 * when present; the artifacts lookup stays as the fallback for paper details that predate the
 * field.
 */

import type { PaperDetail } from "@/components/papers/use-papers";

/** The part of the PDF artifact the reader needs: its id (served by `/files/{id}`). */
export interface ReaderArtifactRef {
  id: string;
}

/** The paper's stored PDF artifact, or `null` when the paper has none. */
export function readerArtifact(paper: PaperDetail): ReaderArtifactRef | null {
  if (paper.reader != null) return { id: paper.reader.artifact_id };
  const artifacts = paper.artifacts ?? [];
  return (
    artifacts.find(
      (artifact) => artifact.kind === "pdf" && artifact.storage_key != null && artifact.storage_key !== "",
    ) ?? null
  );
}

/** Whether the paper has a stored PDF the reader can open. */
export function hasStoredPdf(paper: PaperDetail): boolean {
  return readerArtifact(paper) != null;
}

/** URL the viewer fetches the PDF from (same-origin, session-cookie authenticated). */
export function readerFileUrl(artifact: ReaderArtifactRef): string {
  return `/api/v1/files/${artifact.id}`;
}
