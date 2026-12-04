/**
 * Which PDF the reader opens for a paper, and its file URL (planning T43).
 *
 * Until T40 lands `PaperDetail.reader` (`{artifact_id, mime, page_count}`), the stored PDF is
 * picked from `PaperDetail.artifacts` (kind `pdf` with a `storage_key`). When `reader` appears in
 * the generated schema, resolve it here — a one-line change — and keep the artifacts lookup as
 * the fallback for papers whose detail predates the field.
 */

import type { ArtifactOut, PaperDetail } from "@/components/papers/use-papers";

/** The paper's stored PDF artifact, or `null` when the paper has none. */
export function readerArtifact(paper: PaperDetail): ArtifactOut | null {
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
export function readerFileUrl(artifact: ArtifactOut): string {
  return `/api/v1/files/${artifact.id}`;
}
