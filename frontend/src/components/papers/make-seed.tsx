/**
 * "Add to library": the action-row button of a paper that is not in the library, and its
 * confirm dialog. Adding it does what adding a paper by identifier does
 * (`POST /papers/{id}/library`): the paper is processed like a paper you add.
 *
 * The mutation lives with the caller (the paper header, which stays mounted and shows the
 * toast); this component owns the dialog. Once the paper is in the library the button is gone,
 * so the dialog's focus return goes to `fallbackFocus` instead of the vanished trigger.
 */

import { SproutIcon } from "lucide-react";
import { useRef, useState } from "react";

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
      {!paper.in_library && (
        <Button
          ref={trigger}
          type="button"
          variant="outline"
          className={ACTION_BUTTON}
          onClick={() => openChange(true)}
          title="Add this paper to your library: it is processed like a paper you add"
        >
          <SproutIcon aria-hidden />
          Add to library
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
            <DialogTitle>Add this paper to your library?</DialogTitle>
            <DialogDescription>It is processed like a paper you add.</DialogDescription>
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
              {control.pending ? "Adding…" : "Add to library"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
