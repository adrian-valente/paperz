/**
 * PDF reader with shared annotations (design §9.3).
 * Placeholder from T39 that proves the pdf.js plumbing (worker, cMaps, fonts served from our
 * origin): it renders the first page of the paper's stored PDF. T43 replaces it with the reader
 * (planning/2026-12-04-sprint-4.md). The viewer is lazy-loaded so pdf.js stays out of the main
 * bundle and out of tests that do not need it.
 */

import { lazy, Suspense } from "react";
import { useParams } from "@tanstack/react-router";

import { usePaper } from "@/components/papers/use-papers";

const PdfFirstPage = lazy(() => import("@/routes/reader/PdfFirstPage"));

export function ReaderPage() {
  const { paperId } = useParams({ from: "/papers/$paperId/read" });
  const paper = usePaper(paperId);
  const pdf = paper.data?.artifacts?.find(
    (artifact) => artifact.kind === "pdf" && artifact.storage_key != null && artifact.storage_key !== "",
  );

  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-2xl font-semibold tracking-tight">Reader</h1>
      {paper.data != null && <p className="text-sm text-muted-foreground">{paper.data.title}</p>}
      {paper.data != null && pdf == null && (
        <p className="text-sm text-muted-foreground">This paper has no stored PDF.</p>
      )}
      {pdf != null && (
        <Suspense fallback={<p className="text-sm text-muted-foreground">Loading PDF…</p>}>
          <PdfFirstPage file={`/api/v1/files/${pdf.id}`} />
        </Suspense>
      )}
    </div>
  );
}
