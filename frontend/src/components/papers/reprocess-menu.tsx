/**
 * The paper page's "Reprocess" menu (design §11; planning T23): re-runs pipeline steps for one
 * paper through `POST /api/v1/papers/{id}/reprocess`. `steps: null` re-runs everything; the
 * individual items re-run one step (parse / analyze / explore / …). The response carries the
 * new `reprocess` queue item, so the queue panel and the live SSE events take it from there.
 * A 409 (an open queue item already exists for the paper) is surfaced as the menu's error.
 */

import { RotateCwIcon } from "lucide-react";

import { useReprocessPaper, type StepName } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

/** The re-runnable steps, in pipeline order, with their menu labels. */
const REPROCESS_STEPS: readonly { step: StepName; label: string }[] = [
  { step: "resolve", label: "Resolve metadata" },
  { step: "pdf_search", label: "Search PDF" },
  { step: "parse", label: "Parse (GROBID)" },
  { step: "analyze", label: "Analyze (LLM)" },
  { step: "explore", label: "Explore references" },
];

export function ReprocessMenu({ paperId }: { paperId: string }) {
  const reprocess = useReprocessPaper(paperId);

  return (
    <div className="flex flex-col items-end gap-1">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="outline"
            size="sm"
            disabled={reprocess.isPending}
            title="Re-run pipeline steps for this paper (enqueued as a reprocess queue item)"
          >
            <RotateCwIcon className="size-4" aria-hidden />
            Reprocess
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuLabel>Reprocess</DropdownMenuLabel>
          <DropdownMenuItem
            disabled={reprocess.isPending}
            onSelect={() => reprocess.mutate({ steps: null })}
          >
            All steps
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          {REPROCESS_STEPS.map(({ step, label }) => (
            <DropdownMenuItem
              key={step}
              disabled={reprocess.isPending}
              onSelect={() => reprocess.mutate({ steps: [step] })}
            >
              {label}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      {reprocess.isError && (
        <span className="text-xs text-destructive" role="alert">
          {reprocess.error.message}
        </span>
      )}
    </div>
  );
}
