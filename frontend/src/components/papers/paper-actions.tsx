/**
 * The action row of the library paper header (A2, slide 04): Read (filled; disabled with its
 * reason when there is no PDF), Graph (the ego graph, `OpenGraphLink`), Note (unfolds and
 * focuses the Notes row) and More: reprocess (all steps or one), upload a PDF, copy the citation
 * key, the paper's external pages (DOI, arXiv, PubMed, Semantic Scholar), and — set apart as the
 * last item, in the danger colour — "Delete paper…", which opens the confirm dialog. The row
 * wraps on a narrow window (slide 13); every button keeps its icon and its label. A paper that
 * is not in the library has its own action row (Add to library) on the reference page, which
 * offers no Delete.
 */

import { CopyIcon, EllipsisIcon, ExternalLinkIcon, PencilIcon, Trash2Icon, UploadIcon } from "lucide-react";

import { externalIdLinks } from "@/components/papers/meta";
import { ACTION_BUTTON } from "@/components/papers/paper-ui";
import { ReadButton } from "@/components/papers/read-button";
import { ReprocessMenuItems, type ReprocessSteps } from "@/components/papers/reprocess-menu";
import type { PaperDetail } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { OpenGraphLink } from "@/graph/OpenGraphLink";

export function PaperActions({
  paper,
  onNote,
  onReprocess,
  reprocessing,
  onPickPdf,
  uploading,
  onCopyCitationKey,
  onDelete,
}: {
  paper: PaperDetail;
  onNote: () => void;
  onReprocess: (steps: ReprocessSteps) => void;
  reprocessing: boolean;
  /** Opens the file chooser of the PDF upload. */
  onPickPdf: () => void;
  uploading: boolean;
  onCopyCitationKey: (key: string) => void;
  /** Opens the delete-paper confirm dialog (the More menu's last item). */
  onDelete: () => void;
}) {
  const links = externalIdLinks(paper.ids);
  const citationKey = paper.citation_key ?? null;

  return (
    <div className="mt-5 flex flex-wrap items-center gap-2" data-testid="paper-actions">
      <ReadButton paper={paper} />
      <OpenGraphLink paperId={paper.id} className={ACTION_BUTTON} />
      <Button type="button" variant="outline" className={ACTION_BUTTON} onClick={onNote}>
        <PencilIcon aria-hidden />
        Note
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="outline"
            className={`${ACTION_BUTTON} w-(--height-control) px-0`}
            aria-label="More actions"
            title="More: reprocess, upload a PDF, citation key, external pages"
          >
            <EllipsisIcon aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="min-w-60">
          <ReprocessMenuItems onReprocess={onReprocess} disabled={reprocessing} />
          <DropdownMenuSeparator />
          <DropdownMenuItem disabled={uploading} onSelect={onPickPdf}>
            <UploadIcon aria-hidden />
            {uploading ? "Uploading PDF…" : "Upload PDF…"}
          </DropdownMenuItem>
          <DropdownMenuItem
            disabled={citationKey === null}
            onSelect={() => {
              if (citationKey !== null) onCopyCitationKey(citationKey);
            }}
          >
            <CopyIcon aria-hidden />
            Copy citation key
            {citationKey !== null && (
              <span className="ml-auto pl-3 font-mono text-[0.71875rem] text-ink-2">{citationKey}</span>
            )}
          </DropdownMenuItem>
          {links.length > 0 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel className="text-[0.6875rem] font-semibold tracking-caps text-ink-2 uppercase">
                External pages
              </DropdownMenuLabel>
              {links.map((link) => (
                <DropdownMenuItem key={link.url} asChild>
                  <a href={link.url} target="_blank" rel="noreferrer">
                    <ExternalLinkIcon aria-hidden />
                    {link.label}
                  </a>
                </DropdownMenuItem>
              ))}
            </>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem variant="destructive" onSelect={onDelete} data-testid="delete-paper-menu-item">
            <Trash2Icon aria-hidden />
            Delete paper…
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
