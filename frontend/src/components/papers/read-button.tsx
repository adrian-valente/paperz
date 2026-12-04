/**
 * The "Read" button of the paper page header (planning T43, objective 1 entry point): shown when
 * the paper has a stored PDF, it links to the reader `/papers/$paperId/read`. The PDF is picked
 * the same way the reader picks it (`readerArtifact`), so the button and the reader always agree.
 */

import { Link } from "@tanstack/react-router";
import { BookOpenTextIcon } from "lucide-react";

import { hasStoredPdf } from "@/components/reader/pdf-source";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";

export function ReadButton({ paper }: { paper: PaperDetail }) {
  if (!hasStoredPdf(paper)) return null;
  return (
    <Button
      asChild
      variant="outline"
      size="sm"
      title="Read the stored PDF in the reader"
      data-testid="read-button"
    >
      <Link to="/papers/$paperId/read" params={{ paperId: paper.id }}>
        <BookOpenTextIcon className="size-4" aria-hidden />
        Read
      </Link>
    </Button>
  );
}
