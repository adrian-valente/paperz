/**
 * Global queue controls: pause (with an optional reason, in a dialog) and resume
 * (`POST /queue/pause` / `/queue/resume`), at the top right of Activity. The paused state itself
 * is the notice under the page title in `QueuePage`.
 */

import { Pause, Play } from "lucide-react";
import { useState, type FormEvent } from "react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { usePauseQueue, useResumeQueue, type QueueOverview } from "@/components/queue/api";

export function QueueControls({ overview }: { overview: QueueOverview | null }) {
  const pause = usePauseQueue();
  const resume = useResumeQueue();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");

  const paused = overview?.paused ?? false;
  const error = pause.error ?? resume.error;

  const onPause = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = reason.trim();
    try {
      await pause.mutateAsync(trimmed === "" ? null : trimmed);
      setReason("");
      setOpen(false);
    } catch {
      // Shown inside the dialog via pause.error.
    }
  };

  return (
    <div className="flex flex-col items-end gap-2">
      {error !== null && (
        <Alert variant="destructive" className="max-w-sm py-2">
          <AlertDescription>{error.message}</AlertDescription>
        </Alert>
      )}
      <div className="flex items-center gap-2">
        {paused ? (
          <Button onClick={() => void resume.mutateAsync().catch(() => {})} disabled={resume.isPending} className="h-8 gap-1.5 px-3">
            <Play aria-hidden className="size-3.5" />
            {resume.isPending ? "Resuming…" : "Resume queue"}
          </Button>
        ) : (
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogTrigger asChild>
              <Button variant="outline" disabled={overview === null} className="h-8 gap-1.5 bg-surface px-3">
                <Pause aria-hidden className="size-3.5 text-ink-2" />
                Pause queue
              </Button>
            </DialogTrigger>
            <DialogContent className="bg-popover">
              <DialogHeader>
                <DialogTitle>Pause the queue</DialogTitle>
                <DialogDescription>
                  The running item finishes its current step, then no new items are claimed
                  until you resume.
                </DialogDescription>
              </DialogHeader>
              <form onSubmit={onPause} className="flex flex-col gap-4">
                {pause.isError && (
                  <Alert variant="destructive">
                    <AlertDescription>{pause.error.message}</AlertDescription>
                  </Alert>
                )}
                <div className="flex flex-col gap-2">
                  <Label htmlFor="pause-reason">Reason (optional)</Label>
                  <Input
                    id="pause-reason"
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                    placeholder="e.g. waiting out a source rate limit"
                  />
                </div>
                <DialogFooter>
                  <Button type="submit" disabled={pause.isPending}>
                    {pause.isPending ? "Pausing…" : "Confirm pause"}
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
        )}
      </div>
    </div>
  );
}
