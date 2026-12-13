/**
 * The delete-paper confirm dialog (`DELETE /papers/{paper_id}`): opened from the paper page's
 * More menu ("Delete paper…") and from the failure status line's Delete action.
 *
 * The title is "Delete this paper?"; the body shows the paper's title (its landing URL when
 * untitled), then only the non-zero items of the impact (`GET …/deletion-impact`, loaded when
 * the dialog opens, behind a skeleton line): its PDF and analysis, `N labels`, your note,
 * `N annotations (M by other people)`, and "K papers in your library cite it: they keep the
 * reference as written". While the impact loads a skeleton line stands in.
 *
 * Cancel (default focus) and Delete (danger). Pending and error states are inline, with no
 * double submit; while the impact says `processing`, Delete is disabled and the dialog says so
 * (the API would answer 409). On success the paper's queries are removed from the cache, the
 * library list / counts / labels / graph / queue are invalidated (`useDeletePaper`), the user is
 * navigated back to the list they came from (`paper-list-context.ts`, else `/library`) and a
 * short toast shows `Deleted "<title>"`.
 */

import { useRouter } from "@tanstack/react-router";
import { Trash2Icon } from "lucide-react";

import { readPaperListContext } from "@/components/papers/paper-list-context";
import { useDeletePaper, useDeletionImpact, type PaperDetail } from "@/components/papers/use-papers";
import type { PaperToast } from "@/components/papers/use-paper-toast";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";

/** What the dialog calls the paper: its title, else its landing URL (an untitled failed add). */
function displayName(paper: PaperDetail, landingUrl: string | null): string {
  return paper.title ?? landingUrl ?? "(untitled)";
}

/** One non-zero impact line of the dialog body. */
function ImpactLine({ children }: { children: React.ReactNode }) {
  return (
    <li className="flex items-baseline gap-2 text-[0.90625rem] text-ink-2">
      <span aria-hidden className="text-ink-3">
        ·
      </span>
      <span>{children}</span>
    </li>
  );
}

export function DeletePaperDialog({
  paper,
  open,
  onOpenChange,
  toast,
}: {
  paper: PaperDetail;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The page's toast (the `Deleted "…"` confirmation lives here so it survives the navigation). */
  toast: PaperToast;
}) {
  const router = useRouter();
  const impact = useDeletionImpact(paper.id, open);
  const del = useDeletePaper(paper.id);

  const landingUrl =
    impact.data?.landing_url ??
    (paper.artifacts ?? []).find((artifact) => artifact.kind === "landing_url")?.url ??
    null;
  const name = displayName(paper, landingUrl);

  const confirm = () => {
    if (del.isPending) return; // no double submit
    del.mutate(undefined, {
      onSuccess: () => {
        onOpenChange(false);
        toast.show(`Deleted "${name}"`);
        // Back to the list the user came from (the same rule as the page's back link), else the library.
        const context = readPaperListContext();
        const fromList =
          context !== null && context.ids.includes(paper.id) && context.href !== `/papers/${paper.id}`
            ? context
            : null;
        if (fromList !== null) void router.navigate({ href: fromList.href });
        else void router.navigate({ to: "/library" });
      },
    });
  };

  const processing = impact.data?.processing === true;
  const items: React.ReactNode[] = [];
  if (impact.data !== undefined) {
    const data = impact.data;
    if (data.labels.length > 0) {
      items.push(
        <ImpactLine key="labels">
          {data.labels.length} {data.labels.length === 1 ? "label" : "labels"}
        </ImpactLine>,
      );
    }
    if (data.has_own_note) items.push(<ImpactLine key="note">your note</ImpactLine>);
    if (data.annotations > 0) {
      items.push(
        <ImpactLine key="annotations">
          {data.annotations} {data.annotations === 1 ? "annotation" : "annotations"}
          {data.annotations_by_others > 0 ? ` (${data.annotations_by_others} by other people)` : ""}
        </ImpactLine>,
      );
    }
    if (data.citing_library_papers.length > 0) {
      const k = data.citing_library_papers.length;
      items.push(
        <ImpactLine key="citers">
          {k} {k === 1 ? "paper" : "papers"} in your library {k === 1 ? "cites" : "cite"} it:{" "}
          {k === 1 ? "it keeps" : "they keep"} the reference as written
        </ImpactLine>,
      );
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (del.isPending) return; // do not close mid-delete
        onOpenChange(next);
        if (!next) del.reset();
      }}
    >
      <DialogContent className="bg-popover" data-testid="delete-paper-dialog">
        <DialogHeader>
          <DialogTitle>Delete this paper?</DialogTitle>
          <DialogDescription asChild>
            <div className="flex flex-col gap-1 text-left">
              <p className="font-serif text-[1.05rem] font-semibold text-ink" data-testid="delete-paper-name">
                {name}
              </p>
            </div>
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-1.5" data-testid="delete-paper-impact">
          {impact.isPending ? (
            <Skeleton className="h-4 w-3/4" data-testid="delete-paper-impact-skeleton" />
          ) : impact.isError ? (
            <p role="alert" className="text-[0.8125rem] text-danger">
              Could not load what would be lost: {impact.error.message}
            </p>
          ) : (
            <ul className="flex flex-col gap-1">
              <ImpactLine key="pdf">its PDF and analysis</ImpactLine>
              {items}
            </ul>
          )}
          {processing && (
            <p className="mt-1 text-[0.8125rem] text-ink-2" data-testid="delete-paper-processing">
              This paper is being processed right now, so it cannot be deleted yet — drop the queue
              item on Activity or wait for the run to finish.
            </p>
          )}
          {del.isError && (
            <p role="alert" className="text-[0.8125rem] text-danger" data-testid="delete-paper-error">
              {del.error.message}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" autoFocus disabled={del.isPending} onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={del.isPending || processing || impact.isPending}
            onClick={confirm}
            data-testid="delete-paper-confirm"
          >
            <Trash2Icon aria-hidden />
            {del.isPending ? "Deleting…" : "Delete"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
