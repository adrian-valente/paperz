/**
 * "Human notes" card on the paper page (follow-up round R5; design §4.6
 * `user_paper_state.note_md`): the caller's **private** Markdown note on the paper, as opposed
 * to the LLM's analysis — only the author ever sees it ("Only you can see these notes").
 *
 * - `GET /api/v1/papers/{paper_id}/notes` under `queryKeys.papers.notes(paperId)`;
 * - `PUT /api/v1/papers/{paper_id}/notes` on save; the response is written straight into the
 *   cache. A whitespace-only save clears the note server-side.
 *
 * View mode renders the Markdown with the annotations' renderer (`NoteMarkdown`, no raw HTML,
 * safe links) and shows "Saved <relative time>"; an empty note invites adding one. Edit mode has
 * Write / Preview tabs, Save / Cancel, Cmd/Ctrl+Enter to save, a character counter against the
 * 100 000-character API limit (Save disabled above it), a confirm dialog before discarding
 * unsaved changes on Cancel, and inline errors that keep the draft.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { NoteMarkdown } from "@/components/annotations/note-markdown";
import { formatRelativeTime } from "@/components/annotations/format";
import { TextArea } from "@/components/admin/fields";
import { ApiRequestError, unwrap } from "@/components/papers/use-papers";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";

export type PaperNote = components["schemas"]["PaperNote"];

/** `MAX_NOTE_MD_CHARS` in `backend/paperz/schemas/papers.py` — the API rejects more with 422. */
const MAX_NOTE_MD_CHARS = 100_000;

/** `GET /api/v1/papers/{paper_id}/notes` — the caller's own note on the paper. */
function usePaperNote(paperId: string) {
  return useQuery({
    queryKey: queryKeys.papers.notes(paperId),
    queryFn: () =>
      unwrap<PaperNote>(
        api.GET("/api/v1/papers/{paper_id}/notes", { params: { path: { paper_id: paperId } } }),
      ),
  });
}

/** `PUT /api/v1/papers/{paper_id}/notes` — save (or clear, when whitespace-only) the note. */
function useSavePaperNote(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (noteMd: string): Promise<PaperNote> =>
      unwrap<PaperNote>(
        api.PUT("/api/v1/papers/{paper_id}/notes", {
          params: { path: { paper_id: paperId } },
          body: { note_md: noteMd },
        }),
      ),
    onSuccess: (note) => {
      queryClient.setQueryData(queryKeys.papers.notes(paperId), note);
    },
  });
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiRequestError && error.message !== "" ? error.message : fallback;
}

export function PaperNotesSection({ paperId }: { paperId: string }) {
  const noteQuery = usePaperNote(paperId);
  const save = useSavePaperNote(paperId);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [tab, setTab] = useState<"write" | "preview">("write");
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  const note = noteQuery.data;
  const savedNote = note?.note_md ?? "";
  const dirty = editing && draft !== savedNote;
  const overLimit = draft.length > MAX_NOTE_MD_CHARS;

  const startEdit = () => {
    setDraft(savedNote);
    setTab("write");
    setEditing(true);
  };

  const cancelEdit = () => {
    if (dirty) {
      setConfirmDiscard(true);
    } else {
      setEditing(false);
    }
  };

  const saveNote = () => {
    if (save.isPending || overLimit) return;
    save.mutate(draft, { onSuccess: () => setEditing(false) });
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      saveNote();
    }
  };

  return (
    <Card data-testid="notes-section">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center justify-between gap-2">
          <span>Human notes</span>
          <span className="text-xs font-normal text-muted-foreground">
            Only you can see these notes.
          </span>
        </CardTitle>
      </CardHeader>
      <CardContent>
        {noteQuery.isPending ? (
          <Skeleton className="h-20 w-full" />
        ) : noteQuery.isError ? (
          <p role="alert" className="text-sm text-destructive">
            Could not load your notes: {errorMessage(noteQuery.error, "Request failed.")}
          </p>
        ) : editing ? (
          <div className="flex flex-col gap-3">
            {save.isError && (
              <Alert variant="destructive" data-testid="note-save-error">
                <AlertDescription>
                  Could not save: {errorMessage(save.error, "Request failed.")} Your draft is kept.
                </AlertDescription>
              </Alert>
            )}
            <Tabs
              value={tab}
              onValueChange={(value) => setTab(value === "preview" ? "preview" : "write")}
            >
              <TabsList>
                <TabsTrigger value="write">Write</TabsTrigger>
                <TabsTrigger value="preview">Preview</TabsTrigger>
              </TabsList>
              <TabsContent value="write">
                <TextArea
                  aria-label="Note (Markdown)"
                  data-testid="note-textarea"
                  className="min-h-48"
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={onKeyDown}
                  placeholder="Your private notes on this paper — Markdown supported…"
                />
              </TabsContent>
              <TabsContent value="preview">
                <div className="min-h-48 rounded-md border border-border p-4">
                  {draft.trim() !== "" ? (
                    <NoteMarkdown content={draft} />
                  ) : (
                    <p className="text-sm text-muted-foreground">Nothing to preview yet.</p>
                  )}
                </div>
              </TabsContent>
            </Tabs>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" onClick={saveNote} disabled={save.isPending || overLimit}>
                {save.isPending ? "Saving…" : "Save"}
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={cancelEdit}
                disabled={save.isPending}
              >
                Cancel
              </Button>
              <span
                data-testid="note-char-counter"
                className={cn(
                  "ml-auto text-xs tabular-nums",
                  overLimit ? "font-medium text-destructive" : "text-muted-foreground",
                )}
              >
                {draft.length} / {MAX_NOTE_MD_CHARS}
              </span>
              <span className="text-xs text-muted-foreground">Cmd/Ctrl+Enter saves</span>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            {note != null && note.note_md != null && note.note_md !== "" ? (
              <NoteMarkdown content={note.note_md} />
            ) : (
              <p className="text-sm text-muted-foreground">
                No notes yet — add your own private notes on this paper.
              </p>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" variant="outline" size="sm" onClick={startEdit}>
                {note?.note_md != null && note.note_md !== "" ? "Edit" : "Add notes"}
              </Button>
              {note?.updated_at != null && (
                <span className="text-xs text-muted-foreground">
                  Saved {formatRelativeTime(note.updated_at)}
                </span>
              )}
            </div>
          </div>
        )}
      </CardContent>

      <Dialog open={confirmDiscard} onOpenChange={setConfirmDiscard}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Discard unsaved changes?</DialogTitle>
            <DialogDescription>
              Your note has unsaved changes. Discard them and show the saved note?
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setConfirmDiscard(false)}>
              Keep editing
            </Button>
            <Button
              type="button"
              variant="destructive"
              onClick={() => {
                setConfirmDiscard(false);
                setEditing(false);
              }}
            >
              Discard changes
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
