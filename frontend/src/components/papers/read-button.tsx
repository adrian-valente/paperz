/**
 * The paper page's Read button (A2, slide 04): the only filled button of the action row. With a
 * stored PDF it links to the reader `/papers/$paperId/read` (the PDF picked the way the reader
 * picks it, `readerArtifact`, so the button and the reader always agree); without one it stays in
 * place, disabled, and says why (tooltip and accessible description).
 */

import { useId } from "react";
import { Link } from "@tanstack/react-router";
import { BookOpenTextIcon } from "lucide-react";

import { readUnavailableReason } from "@/components/papers/paper-previews";
import { PRIMARY_BUTTON } from "@/components/papers/paper-ui";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";

export function ReadButton({ paper }: { paper: PaperDetail }) {
  const reasonId = useId();
  const reason = readUnavailableReason(paper);
  if (reason === null) {
    return (
      <Button asChild className={PRIMARY_BUTTON} title="Read the stored PDF in the reader" data-testid="read-button">
        <Link to="/papers/$paperId/read" params={{ paperId: paper.id }}>
          <BookOpenTextIcon aria-hidden />
          Read
        </Link>
      </Button>
    );
  }
  return (
    <span title={reason} className="inline-flex">
      <Button disabled className={PRIMARY_BUTTON} aria-describedby={reasonId}>
        <BookOpenTextIcon aria-hidden />
        Read
      </Button>
      <span id={reasonId} className="sr-only">
        {reason}
      </span>
    </span>
  );
}
