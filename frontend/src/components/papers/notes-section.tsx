/**
 * The Notes row's panel (A3 Yours group; follow-up round R5, design §4.6
 * `user_paper_state.note_md`): the caller's **private** Markdown note on the paper, as opposed to
 * the LLM's analysis — only its author ever sees it.
 *
 * - `GET /api/v1/papers/{paper_id}/notes` under `queryKeys.papers.notes(paperId)`;
 * - `PUT /api/v1/papers/{paper_id}/notes` on save; the response is written straight into the
 *   cache, and the paper detail is refreshed so the row's preview (`note_preview`) follows. A
 *   whitespace-only save clears the note server-side.
 *
 * View mode renders the Markdown with the annotations' renderer (`NoteMarkdown`, no raw HTML,
 * safe links) and shows "Saved <relative time>"; an empty note invites adding one. Edit mode has
 * Write / Preview tabs, Save / Cancel, Cmd/Ctrl+Enter to save, a character counter against the
 * 100 000-character API limit (Save disabled above it), a confirm dialog before discarding
 * unsaved changes on Cancel, and inline errors that keep the draft.
 *
 * `editRequest` (a counter): each increment — the header's Note button — opens the editor (an
 * empty note) or focuses Edit (an existing note).
 */

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { NoteMarkdown } from "@/components/annotations/note-markdown";
import { formatRelativeTime } from "@/components/annotations/format";
import { TextArea } from "@/components/admin/fields";
import { PANEL_FOOT, SMALL_BUTTON } from "@/components/papers/paper-ui";
import { ApiRequestError, unwrap } from "@/components/papers/use-papers";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
      // The Notes row's preview is the detail's `note_preview`.
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
    },
  });
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiRequestError && error.message !== "" ? error.message : fallback;
}

export function PaperNotesSection({ paperId, editRequest = 0 }: { paperId: string; editRequest?: number }) {
  const noteQuery = usePaperNote(paperId);
  const save = useSavePaperNote(paperId);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [tab, setTab] = useState<"write" | "preview">("write");
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const editButtonRef = useRef<HTMLButtonElement>(null);
  const [handledRequest, setHandledRequest] = useState(0);

  const note = noteQuery.data;
  const savedNote = note?.note_md ?? "";
  const hasNote = savedNote !== "";
  const dirty = editing && draft !== savedNote;
  const overLimit = draft.length > MAX_NOTE_MD_CHARS;

  const startEdit = () => {
    setDraft(savedNote);
    setTab("write");
    setEditing(true);
  };

  // The header's Note button: write a new note, or go to the existing one's Edit.
  if (editRequest > handledRequest && noteQuery.isSuccess) {
    setHandledRequest(editRequest);
    if (!hasNote && !editing) startEdit();
  }
  useEffect(() => {
    if (handledRequest === 0) return;
    if (editing) textareaRef.current?.focus({ preventScroll: true });
    else editButtonRef.current?.focus({ preventScroll: true });
  }, [handledRequest, editing]);

  const cancelEdit = () => {
    if (dirty) setConfirmDiscard(true);
    else setEditing(false);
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
    if (event.key === "Escape" && editing) {
      // Esc in the editor cancels the edit, not the whole row.
      event.preventDefault();
      cancelEdit();
    }
  };

  return (
    <div data-testid="notes-section">
      {noteQuery.isPending ? (
        <div role="status" aria-label="Loading your note" className="flex flex-col gap-2 motion-safe:animate-pulse">
          <SkeletonBlock className="h-4 w-[86%]" />
          <SkeletonBlock className="h-4 w-[64%]" />
        </div>
      ) : noteQuery.isError ? (
        <p role="alert" className="text-sm text-danger">
          Could not load your notes: {errorMessage(noteQuery.error, "Request failed.")}
        </p>
      ) : editing ? (
        // The editor's controls start where the other unfolded rows start their content.
        <div className="flex flex-col gap-3 pt-3">
          {save.isError && (
            <Alert variant="destructive" data-testid="note-save-error">
              <AlertDescription>
                Could not save: {errorMessage(save.error, "Request failed.")} Your draft is kept.
              </AlertDescription>
            </Alert>
          )}
          <Tabs value={tab} onValueChange={(value) => setTab(value === "preview" ? "preview" : "write")}>
            <TabsList>
              <TabsTrigger value="write">Write</TabsTrigger>
              <TabsTrigger value="preview">Preview</TabsTrigger>
            </TabsList>
            <TabsContent value="write">
              <TextArea
                ref={textareaRef}
                aria-label="Note (Markdown)"
                data-testid="note-textarea"
                className="min-h-48 bg-surface font-serif text-[1rem] leading-[25px]"
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={onKeyDown}
                placeholder="Your private notes on this paper — Markdown supported…"
              />
            </TabsContent>
            <TabsContent value="preview">
              <div className="min-h-48 rounded-md border border-line p-4">
                {draft.trim() !== "" ? (
                  <NoteMarkdown content={draft} />
                ) : (
                  <p className="text-sm text-ink-2">Nothing to preview yet.</p>
                )}
              </div>
            </TabsContent>
          </Tabs>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" className="h-8 rounded-sm" onClick={saveNote} disabled={save.isPending || overLimit}>
              {save.isPending ? "Saving…" : "Save"}
            </Button>
            <Button type="button" variant="outline" className={SMALL_BUTTON} onClick={cancelEdit} disabled={save.isPending}>
              Cancel
            </Button>
            <span
              data-testid="note-char-counter"
              className={cn("ml-auto text-xs tabular-nums", overLimit ? "font-medium text-danger" : "text-ink-2")}
            >
              {draft.length} / {MAX_NOTE_MD_CHARS}
            </span>
            <span className="text-xs text-ink-2">Cmd/Ctrl+Enter saves</span>
          </div>
        </div>
      ) : (
        <div className="flex flex-col">
          {hasNote ? (
            <div className="font-serif text-[1rem] leading-[25px]">
              <NoteMarkdown content={savedNote} />
            </div>
          ) : (
            <p className="text-[0.84375rem] text-ink-2">No note yet. Write what you want to remember about this paper.</p>
          )}
          <div className={PANEL_FOOT}>
            <span>
              Only you can see this note
              {note?.updated_at != null && <> · saved {formatRelativeTime(note.updated_at)}</>}
            </span>
            <span className="flex-1" />
            <Button ref={editButtonRef} type="button" variant="outline" className={SMALL_BUTTON} onClick={startEdit}>
              {hasNote ? "Edit" : "Add notes"}
            </Button>
          </div>
        </div>
      )}

      <Dialog open={confirmDiscard} onOpenChange={setConfirmDiscard}>
        <DialogContent className="bg-popover">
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
    </div>
  );
}
