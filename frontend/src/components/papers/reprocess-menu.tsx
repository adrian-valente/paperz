/**
 * Reprocess (design §11; planning T23): re-runs pipeline steps for one paper through
 * `POST /api/v1/papers/{id}/reprocess`. `steps: null` re-runs everything; one step re-runs only
 * that step (resolve, PDF search, parse, analyze, explore). The response carries the new
 * `reprocess` queue item, so the status line and the Processing row take it from there. A 409 (an
 * open queue item already exists for the paper) is surfaced by the caller.
 *
 * Two forms (sprint 5): `ReprocessMenuItems` inside the page's More menu (all steps, then one
 * step in a submenu), and `ReprocessMenu`, the Processing row's own button.
 */

import { RotateCwIcon } from "lucide-react";

import { PIPELINE_STEPS } from "@/components/papers/analysis";
import { SMALL_BUTTON } from "@/components/papers/paper-ui";
import { useReprocessPaper, type StepName } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export type ReprocessSteps = StepName[] | null;

/** The More menu's reprocess entries: "Reprocess all steps" and a "Reprocess one step" submenu. */
export function ReprocessMenuItems({
  onReprocess,
  disabled = false,
}: {
  onReprocess: (steps: ReprocessSteps) => void;
  disabled?: boolean;
}) {
  return (
    <>
      <DropdownMenuItem disabled={disabled} onSelect={() => onReprocess(null)}>
        <RotateCwIcon aria-hidden />
        Reprocess all steps
      </DropdownMenuItem>
      <DropdownMenuSub>
        <DropdownMenuSubTrigger disabled={disabled} className="pl-8">
          Reprocess one step
        </DropdownMenuSubTrigger>
        <DropdownMenuSubContent>
          {PIPELINE_STEPS.map(({ step, label }) => (
            <DropdownMenuItem key={step} disabled={disabled} onSelect={() => onReprocess([step])}>
              {label}
            </DropdownMenuItem>
          ))}
        </DropdownMenuSubContent>
      </DropdownMenuSub>
    </>
  );
}

/** The Processing row's reprocess button: all steps or one step. */
export function ReprocessMenu({ paperId }: { paperId: string }) {
  const reprocess = useReprocessPaper(paperId);
  return (
    <div className="flex flex-col items-end gap-1">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="outline"
            className={SMALL_BUTTON}
            disabled={reprocess.isPending}
            title="Re-run pipeline steps for this paper (enqueued as a reprocess queue item)"
          >
            <RotateCwIcon aria-hidden />
            Reprocess
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuLabel>Reprocess</DropdownMenuLabel>
          <DropdownMenuItem disabled={reprocess.isPending} onSelect={() => reprocess.mutate({ steps: null })}>
            All steps
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          {PIPELINE_STEPS.map(({ step, label }) => (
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
        <span className="text-xs text-danger" role="alert">
          {reprocess.error.message}
        </span>
      )}
    </div>
  );
}
