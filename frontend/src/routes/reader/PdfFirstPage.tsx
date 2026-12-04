/**
 * T39 placeholder viewer: page 1 of a PDF with its text layer. T43 replaces it.
 */

import { useState } from "react";

import { Document, Page, pdfDocumentOptions } from "@/lib/pdfjs";

export default function PdfFirstPage({ file }: { file: string }) {
  const [pages, setPages] = useState<number | null>(null);
  return (
    <div data-testid="pdf-viewer" data-page-count={pages ?? undefined}>
      <Document
        file={file}
        options={pdfDocumentOptions}
        onLoadSuccess={(doc) => setPages(doc.numPages)}
        error={<p className="text-sm text-destructive">Could not load the PDF.</p>}
      >
        <Page pageNumber={1} width={800} />
      </Document>
    </div>
  );
}
