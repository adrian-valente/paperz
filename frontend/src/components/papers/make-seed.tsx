/**
 * "Make seed" (follow-up F1): the action-row button of a paper that is not a seed, and its
 * confirm dialog. Making a paper a seed does what adding it does (`POST /papers/{id}/seed`):
 * it is processed at depth 0 and its unprocessed references at depth 1; outputs already up to
 * date are not recomputed. The dialog says how many references that is
 * (`reference_counts.unprocessed`, from the server).
 *
 * The mutation lives with the caller (the paper header, which stays mounted and shows the
 * toast); this component owns the dialog. Once the paper is a seed the button is gone, so the
 * dialog's focus return goes to `fallbackFocus` instead of the vanished trigger.
 */

import { SproutIcon } from "lucide-react";
import { useRef, useState } from "react";

import { makeSeedConsequence } from "@/components/papers/make-seed-copy";
import { ACTION_BUTTON, PRIMARY_BUTTON } from "@/components/papers/paper-ui";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

export interface MakeSeedControl {
  /** Makes the paper a seed; resolves once the server answered. */
  onConfirm: () => Promise<unknown>;
  pending: boolean;
  /** The last attempt's error message, or null. */
  error: string | null;
  /** Clears the error (when the dialog opens again). */
  reset: () => void;
}

export function MakeSeed({
  paper,
  control,
  fallbackFocus,
}: {
  paper: PaperDetail;
  control: MakeSeedControl;
  /** Takes the focus when the dialog closes on a paper that became a seed (no trigger left). */
  fallbackFocus: () => void;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const unprocessed = paper.reference_counts?.unprocessed ?? 0;

  const openChange = (next: boolean) => {
    if (next) control.reset();
    // Closing mid-request is fine: the request completes and the page updates in place.
    setOpen(next);
  };
  const confirm = () => {
    control.onConfirm().then(
      () => setOpen(false),
      () => undefined, // the error shows in the dialog (`control.error`)
    );
  };

  return (
    <>
      {!paper.is_seed && (
        <Button
          ref={trigger}
          type="button"
          variant="outline"
          className={ACTION_BUTTON}
          onClick={() => openChange(true)}
          title="Make this paper a seed: process it and its references like a paper you add"
        >
          <SproutIcon aria-hidden />
          Make seed
        </Button>
      )}
      <Dialog open={open} onOpenChange={openChange}>
        <DialogContent
          className="bg-popover sm:max-w-md"
          onCloseAutoFocus={(event) => {
            if (trigger.current?.isConnected) return;
            event.preventDefault();
            fallbackFocus();
          }}
        >
          <DialogHeader>
            <DialogTitle>Make this paper a seed?</DialogTitle>
            <DialogDescription>{makeSeedConsequence(unprocessed)}</DialogDescription>
          </DialogHeader>
          {control.error !== null && (
            <p role="alert" className="text-sm text-danger">
              {control.error}
            </p>
          )}
          <DialogFooter className="gap-2">
            <Button type="button" variant="outline" className={ACTION_BUTTON} onClick={() => openChange(false)}>
              Cancel
            </Button>
            <Button type="button" className={PRIMARY_BUTTON} onClick={confirm} disabled={control.pending}>
              <SproutIcon aria-hidden />
              {control.pending ? "Making seed…" : "Make seed"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
