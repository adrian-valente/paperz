/**
 * The reader's annotation sidebar (planning T47, objective 2), rendered in the viewer's
 * `sidebar` slot: the paper's annotations on the current PDF, grouped by page, each with color,
 * quote (clamped), note (Markdown, no raw HTML), author and relative time. Clicking one scrolls
 * to it (`scrollToPage(page, y0)`) and flashes it. The author can edit color/note and delete
 * (with a confirm); other users see read-only items. Annotations on a replaced PDF are listed in
 * an "On another PDF" group (quote + page, not scrollable).
 */

import { useMemo, useState } from "react";
import { PencilIcon, TrashIcon } from "lucide-react";

import {
  ANNOTATION_COLORS,
  COLOR_DOT_CLASS,
  COLOR_SWATCH_CLASS,
} from "@/components/annotations/colors";
import { formatRelativeTime } from "@/components/annotations/format";
import { NoteMarkdown } from "@/components/annotations/note-markdown";
import {
  MAX_NOTE_CHARS,
  NO_ANNOTATIONS,
  groupByPage,
  useDeleteAnnotation,
  useUpdateAnnotation,
  type AnnotationOut,
  type PaperAnnotationsResponse,
} from "@/components/annotations/use-annotations";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

export interface AnnotationSidebarProps {
  paperId: string;
  data: PaperAnnotationsResponse | undefined;
  isLoading: boolean;
  isError: boolean;
  error?: unknown;
  selectedId: string | null;
  flashId: string | null;
  /**
   * Select + flash an annotation, scrolling to it when it is on the current PDF
   * (annotations on a replaced PDF are only selected).
   */
  onReveal: (annotation: AnnotationOut) => void;
}

export function AnnotationSidebar({
  paperId,
  data,
  isLoading,
  isError,
  error,
  selectedId,
  flashId,
  onReveal,
}: AnnotationSidebarProps) {
  const current = data?.current ?? NO_ANNOTATIONS;
  const otherPdfs = data?.other_pdfs ?? NO_ANNOTATIONS;
  const pageGroups = useMemo(() => groupByPage(current), [current]);

  return (
    <div className="flex flex-col gap-3" data-testid="annotation-sidebar">
      <h2 className="text-sm font-semibold">Annotations</h2>
      {isLoading && (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      )}
      {isError && (
        <Alert variant="destructive">
          <AlertDescription>Could not load annotations{error instanceof Error ? `: ${error.message}` : ""}.</AlertDescription>
        </Alert>
      )}
      {!isLoading && !isError && current.length === 0 && otherPdfs.length === 0 && (
        <p className="text-xs text-muted-foreground">
          No annotations yet — select text in the PDF to highlight it.
        </p>
      )}
      {pageGroups.map(([page, items]) => (
        <section key={page} data-testid={`sidebar-page-${page}`} className="flex flex-col gap-1.5">
          <h3 className="text-xs font-medium text-muted-foreground">Page {page}</h3>
          <ul className="flex flex-col gap-1.5">
            {items.map((annotation) => (
              <SidebarItem
                key={annotation.id}
                paperId={paperId}
                annotation={annotation}
                selectedId={selectedId}
                flashId={flashId}
                onReveal={onReveal}
              />
            ))}
          </ul>
        </section>
      ))}
      {otherPdfs.length > 0 && (
        <section data-testid="sidebar-other-pdfs" className="flex flex-col gap-1.5">
          <h3 className="text-xs font-medium text-muted-foreground">On another PDF</h3>
          <ul className="flex flex-col gap-1.5">
            {otherPdfs.map((annotation) => (
              <SidebarItem
                key={annotation.id}
                paperId={paperId}
                annotation={annotation}
                selectedId={selectedId}
                flashId={flashId}
                onReveal={onReveal}
              />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

interface SidebarItemProps {
  paperId: string;
  annotation: AnnotationOut;
  selectedId: string | null;
  flashId: string | null;
  onReveal: (annotation: AnnotationOut) => void;
}

function SidebarItem({
  paperId,
  annotation,
  selectedId,
  flashId,
  onReveal,
}: SidebarItemProps) {
  const update = useUpdateAnnotation(paperId);
  const del = useDeleteAnnotation(paperId);
  const [editing, setEditing] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [color, setColor] = useState(annotation.color);
  const [note, setNote] = useState(annotation.note_md ?? "");

  const selected = annotation.id === selectedId;

  const saveEdit = (): void => {
    update.mutate(
      { annotationId: annotation.id, body: { color, note_md: note === "" ? null : note } },
      { onSuccess: () => setEditing(false) },
    );
  };

  return (
    <li
      data-testid={`sidebar-annotation-${annotation.id}`}
      data-selected={selected ? "true" : undefined}
      className={cn(
        "rounded-md border p-2 text-sm",
        selected && "border-primary bg-accent",
        annotation.id === flashId && "animate-pulse",
      )}
    >
      <button
        type="button"
        className="flex w-full flex-col gap-1 text-left"
        data-testid={`sidebar-annotation-button-${annotation.id}`}
        onClick={() => onReveal(annotation)}
      >
        <span className="flex items-center gap-1.5">
          <span
            aria-hidden
            className={cn("inline-block size-2.5 shrink-0 rounded-full", COLOR_DOT_CLASS[annotation.color])}
          />
          <span className="text-xs text-muted-foreground">p. {annotation.page}</span>
        </span>
        <span className="line-clamp-2 text-sm leading-5">{annotation.quote}</span>
      </button>
      {annotation.note_md != null && annotation.note_md !== "" && <NoteMarkdown content={annotation.note_md} className="mt-1" />}
      <div className="mt-1 flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>
          {annotation.author.name} · {formatRelativeTime(annotation.updated_at)}
        </span>
        {(annotation.can_edit || annotation.can_delete) && !editing && !confirmingDelete && (
          <span className="flex items-center gap-1">
            {annotation.can_edit && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-6 px-1.5"
                aria-label={`Edit annotation ${annotation.id}`}
                data-testid={`sidebar-edit-${annotation.id}`}
                onClick={() => {
                  setColor(annotation.color);
                  setNote(annotation.note_md ?? "");
                  setEditing(true);
                }}
              >
                <PencilIcon className="size-3.5" aria-hidden />
              </Button>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-6 px-1.5 text-destructive"
              aria-label={`Delete annotation ${annotation.id}`}
              data-testid={`sidebar-delete-${annotation.id}`}
              onClick={() => setConfirmingDelete(true)}
            >
              <TrashIcon className="size-3.5" aria-hidden />
            </Button>
          </span>
        )}
      </div>
      {editing && (
        <div className="mt-2 flex flex-col gap-2" data-testid={`sidebar-edit-form-${annotation.id}`}>
          <div className="flex items-center gap-1.5" role="group" aria-label="Highlight color">
            {ANNOTATION_COLORS.map((candidate) => (
              <button
                key={candidate}
                type="button"
                aria-label={`Color ${candidate}`}
                aria-pressed={color === candidate}
                data-testid={`sidebar-color-${annotation.id}-${candidate}`}
                className={cn(
                  "size-5 rounded-full border border-black/10",
                  COLOR_SWATCH_CLASS[candidate],
                  color === candidate && "ring-2 ring-offset-1 ring-foreground/60",
                )}
                onClick={() => setColor(candidate)}
              />
            ))}
          </div>
          <textarea
            aria-label="Note (Markdown)"
            data-testid={`sidebar-note-input-${annotation.id}`}
            className="h-20 w-full rounded-md border bg-background p-1.5 text-xs"
            maxLength={MAX_NOTE_CHARS}
            value={note}
            onChange={(event) => setNote(event.target.value)}
          />
          <div className="flex items-center justify-end gap-1.5">
            <span className="mr-auto text-xs text-muted-foreground">
              {note.length}/{MAX_NOTE_CHARS}
            </span>
            <Button type="button" variant="ghost" size="sm" onClick={() => setEditing(false)}>
              Cancel
            </Button>
            <Button
              type="button"
              size="sm"
              data-testid={`sidebar-save-${annotation.id}`}
              disabled={update.isPending}
              onClick={saveEdit}
            >
              Save
            </Button>
          </div>
          {update.isError && (
            <Alert variant="destructive">
              <AlertDescription>Could not save: {update.error.message}</AlertDescription>
            </Alert>
          )}
        </div>
      )}
      {confirmingDelete && (
        <div className="mt-2 flex items-center gap-2" data-testid={`sidebar-confirm-delete-${annotation.id}`}>
          <span className="text-xs">Delete this annotation?</span>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            className="h-6 px-1.5"
            data-testid={`sidebar-confirm-delete-button-${annotation.id}`}
            disabled={del.isPending}
            onClick={() => del.mutate(annotation.id, { onSuccess: () => setConfirmingDelete(false) })}
          >
            Delete
          </Button>
          <Button type="button" variant="ghost" size="sm" className="h-6 px-1.5" onClick={() => setConfirmingDelete(false)}>
            Cancel
          </Button>
        </div>
      )}
      {del.isError && (
        <Alert variant="destructive">
          <AlertDescription>Could not delete: {del.error.message}</AlertDescription>
        </Alert>
      )}
    </li>
  );
}
