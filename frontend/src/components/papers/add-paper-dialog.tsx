/**
 * Add-paper dialog (library page): paste any identifier or URL (DOI, arXiv ID, bioRxiv or
 * PubMed URL, …) and `POST /api/v1/papers` resolves it. The response tells whether the paper was
 * created or already in the library (`created` flag), and links to the paper page either way.
 * Closing the dialog clears it (identifier, result, error), so a reopened dialog never submits
 * the previous identifier again.
 */

import { useState, type FormEvent } from "react";
import { Link } from "@tanstack/react-router";
import { PlusIcon } from "lucide-react";

import { useAddPaper, type AddPaperResponse } from "@/components/papers/use-papers";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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

export function AddPaperDialog() {
  const [open, setOpen] = useState(false);
  const [identifier, setIdentifier] = useState("");
  const [result, setResult] = useState<AddPaperResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const addPaper = useAddPaper();

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = identifier.trim();
    if (trimmed === "") return;
    setError(null);
    setResult(null);
    try {
      setResult(await addPaper.mutateAsync(trimmed));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not add the paper.");
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) {
          setIdentifier("");
          setResult(null);
          setError(null);
        }
      }}
    >
      <DialogTrigger asChild>
        <Button>
          <PlusIcon className="size-4" aria-hidden />
          Add paper
        </Button>
      </DialogTrigger>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>Add a paper</DialogTitle>
          <DialogDescription>
            Paste a DOI, arXiv ID, bioRxiv or PubMed URL, or any other identifier. If the paper is
            already in your library, you get a link to it instead of a duplicate.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={onSubmit} className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="add-paper-identifier">Identifier or URL</Label>
            <Input
              id="add-paper-identifier"
              value={identifier}
              onChange={(event) => setIdentifier(event.target.value)}
              placeholder="10.48550/arXiv.1706.03762"
              autoFocus
            />
          </div>
          {error != null && (
            <Alert variant="destructive">
              <AlertTitle>Could not add the paper</AlertTitle>
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          )}
          {result != null && (
            <Alert>
              <AlertTitle>{result.created ? "Added to your library" : "Already in your library"}</AlertTitle>
              <AlertDescription>
                <Link
                  to="/papers/$paperId"
                  params={{ paperId: result.paper.id }}
                  className="underline underline-offset-2 hover:text-foreground"
                >
                  Open {result.paper.title ?? "the paper"}
                </Link>
              </AlertDescription>
            </Alert>
          )}
          <DialogFooter>
            <Button type="submit" disabled={addPaper.isPending || identifier.trim() === ""}>
              {addPaper.isPending ? "Adding…" : "Add paper"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
