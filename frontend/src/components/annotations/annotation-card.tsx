/**
 * The body of one annotation wherever the reader shows it (sprint 5, A6): its note (Markdown, no
 * raw HTML), author and relative time, and — for its author — edit (colour and note, ⌘Enter
 * saves, Esc cancels) and delete with a confirm; an admin may delete; anyone else reads only.
 * Used by the margin cards (`margin-notes.tsx`), the per-page list (`annotation-sidebar.tsx`) and
 * the note shown under a selected highlight in the narrow reader (`annotation-overlay.tsx`);
 * `testIdPrefix` keeps their test ids apart.
 */

import { PencilIcon, TrashIcon } from "lucide-react";
import { useState, type ReactNode } from "react";

import { ANNOTATION_COLORS, COLOR_SWATCH_CLASS } from "@/components/annotations/colors";
import { formatRelativeTime } from "@/components/annotations/format";
import { NoteMarkdown } from "@/components/annotations/note-markdown";
import {
  MAX_NOTE_CHARS,
  useDeleteAnnotation,
  useUpdateAnnotation,
  type AnnotationOut,
} from "@/components/annotations/use-annotations";
import { cn } from "@/lib/utils";

/** Small quiet buttons of the card (`rr-btn sm quiet`, 24 px). */
const CARD_BUTTON = cn(
  "inline-flex h-6 items-center justify-center gap-1 rounded-[6px] px-1.5 text-xs font-[560] text-ink-2",
  "outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50",
  "disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-3.5",
);
const PRIMARY_SMALL =
  "inline-flex h-7 items-center rounded-sm bg-primary px-2.5 text-xs font-[560] text-primary-foreground outline-none hover:bg-accent-hover focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50";
const DANGER_SMALL =
  "inline-flex h-7 items-center rounded-sm bg-danger px-2.5 text-xs font-[560] text-white outline-none hover:opacity-90 focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50 dark:text-[#1d1b18]";

/** The note's text, at the card's 13/19 rhythm. */
const NOTE_TEXT = "text-[0.8125rem] leading-[19px] text-ink [&_li]:leading-[19px] [&_p]:leading-[19px]";

export interface AnnotationCardProps {
  paperId: string;
  annotation: AnnotationOut;
  /** Prefix of the test ids (`sidebar`, `margin`, `peek`). */
  testIdPrefix: string;
  /** Delete (and "Add note" on a bare highlight) show only when true; edit always shows for its
   * author. */
  expanded: boolean;
  /** Clamp a long note to six lines (the margin, while not selected). */
  clampNote?: boolean;
  /** A line before the meta (the list's page label of another PDF's annotation). */
  metaPrefix?: ReactNode;
  className?: string;
}

export function AnnotationCard({
  paperId,
  annotation,
  testIdPrefix: prefix,
  expanded,
  clampNote = false,
  metaPrefix,
  className,
}: AnnotationCardProps) {
  const update = useUpdateAnnotation(paperId);
  const del = useDeleteAnnotation(paperId);
  const [editing, setEditing] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [color, setColor] = useState(annotation.color);
  const [note, setNote] = useState(annotation.note_md ?? "");
  const id = annotation.id;
  const hasNote = annotation.note_md != null && annotation.note_md !== "";

  const startEditing = (): void => {
    setColor(annotation.color);
    setNote(annotation.note_md ?? "");
    setConfirmingDelete(false);
    setEditing(true);
  };
  const saveEdit = (): void => {
    update.mutate(
      { annotationId: id, body: { color, note_md: note === "" ? null : note } },
      { onSuccess: () => setEditing(false) },
    );
  };

  return (
    <div className={cn("flex min-w-0 flex-col", className)} data-annotation-ui="">
      {hasNote && !editing && (
        <NoteMarkdown content={annotation.note_md ?? ""} className={cn(NOTE_TEXT, clampNote && "line-clamp-6")} />
      )}
      {!editing && (
        <div className={cn("flex min-h-6 items-center gap-1.5 text-[0.71875rem] text-ink-2", hasNote && "mt-1.5")}>
          {metaPrefix}
          <span className="min-w-0 truncate">
            {!hasNote && "Highlight · "}
            {annotation.author.name} · {formatRelativeTime(annotation.updated_at)}
          </span>
          <span className="ml-auto flex shrink-0 items-center">
            {annotation.can_edit && !confirmingDelete && (
              <button
                type="button"
                className={CARD_BUTTON}
                aria-label={hasNote ? `Edit the note of annotation ${id}` : `Add a note to annotation ${id}`}
                title={hasNote ? "Edit the note and colour" : "Add a note"}
                data-testid={`${prefix}-edit-${id}`}
                onClick={(event) => {
                  event.stopPropagation();
                  startEditing();
                }}
              >
                <PencilIcon aria-hidden />
                {!hasNote && expanded && "Add note"}
              </button>
            )}
            {annotation.can_delete && expanded && !confirmingDelete && (
              <button
                type="button"
                className={cn(CARD_BUTTON, "hover:text-danger")}
                aria-label={`Delete annotation ${id}`}
                title="Delete"
                data-testid={`${prefix}-delete-${id}`}
                onClick={(event) => {
                  event.stopPropagation();
                  setEditing(false);
                  setConfirmingDelete(true);
                }}
              >
                <TrashIcon aria-hidden />
              </button>
            )}
          </span>
        </div>
      )}
      {editing && (
        <div className="flex flex-col gap-2" data-testid={`${prefix}-edit-form-${id}`} onClick={(event) => event.stopPropagation()}>
          <div className="flex items-center gap-1.5" role="group" aria-label="Highlight color">
            {ANNOTATION_COLORS.map((candidate) => (
              <button
                key={candidate}
                type="button"
                aria-label={`Color ${candidate}`}
                aria-pressed={color === candidate}
                data-testid={`${prefix}-color-${id}-${candidate}`}
                className={cn(
                  "size-[18px] rounded-full shadow-[inset_0_0_0_1px_rgb(0_0_0/0.12)] outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
                  COLOR_SWATCH_CLASS[candidate],
                  color === candidate && "ring-2 ring-ink-2 ring-offset-2 ring-offset-surface",
                )}
                onClick={() => setColor(candidate)}
              />
            ))}
          </div>
          <textarea
            aria-label="Note (Markdown)"
            data-testid={`${prefix}-note-input-${id}`}
            className="h-24 w-full resize-none rounded-sm bg-surface-2 p-2 text-[0.8125rem] leading-[19px] text-ink outline-none placeholder:text-ink-2 focus-visible:ring-2 focus-visible:ring-ring/50"
            maxLength={MAX_NOTE_CHARS}
            placeholder="Markdown note…"
            value={note}
            // The editor opens from a click on Edit; its field takes the typing.
            autoFocus
            onChange={(event) => setNote(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                event.preventDefault();
                saveEdit();
              } else if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                setEditing(false);
              }
            }}
          />
          <div className="flex items-center justify-end gap-1.5">
            <span className="mr-auto text-[0.6875rem] text-ink-2 tabular-nums">
              {note.length}/{MAX_NOTE_CHARS}
            </span>
            <button type="button" className={cn(CARD_BUTTON, "h-7 px-2.5")} onClick={() => setEditing(false)}>
              Cancel
            </button>
            <button
              type="button"
              className={PRIMARY_SMALL}
              data-testid={`${prefix}-save-${id}`}
              disabled={update.isPending}
              onClick={saveEdit}
              title="Save (⌘Enter)"
            >
              Save
            </button>
          </div>
          {update.isError && (
            <p role="alert" className="text-xs text-danger">
              Could not save: {update.error.message}
            </p>
          )}
        </div>
      )}
      {confirmingDelete && (
        <div
          className="mt-1.5 flex items-center gap-1.5"
          data-testid={`${prefix}-confirm-delete-${id}`}
          onClick={(event) => event.stopPropagation()}
        >
          <span className="mr-auto text-xs text-ink">Delete this {hasNote ? "note" : "highlight"}?</span>
          <button type="button" className={cn(CARD_BUTTON, "h-7 px-2.5")} onClick={() => setConfirmingDelete(false)}>
            Cancel
          </button>
          <button
            type="button"
            className={DANGER_SMALL}
            data-testid={`${prefix}-confirm-delete-button-${id}`}
            disabled={del.isPending}
            onClick={() => del.mutate(id, { onSuccess: () => setConfirmingDelete(false) })}
          >
            Delete
          </button>
        </div>
      )}
      {del.isError && (
        <p role="alert" className="mt-1 text-xs text-danger">
          Could not delete: {del.error.message}
        </p>
      )}
    </div>
  );
}
