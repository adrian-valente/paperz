/**
 * The action row of the paper header (A2, slide 04): Read (filled; disabled with its reason when
 * there is no PDF), Graph (the ego graph, `OpenGraphLink`), Note (unfolds and focuses the Notes
 * row), Add to library (only on a paper that is not in the library, with its confirm) and More:
 * reprocess (all steps or one), upload a PDF, copy the citation key, and the paper's external
 * pages (DOI, arXiv, PubMed, Semantic Scholar). The row wraps on a narrow window (slide 13);
 * every button keeps its icon and its label.
 */

import { CopyIcon, EllipsisIcon, ExternalLinkIcon, PencilIcon, UploadIcon } from "lucide-react";
import { useRef } from "react";

import { MakeSeed, type MakeSeedControl } from "@/components/papers/make-seed";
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
  seed,
}: {
  paper: PaperDetail;
  onNote: () => void;
  onReprocess: (steps: ReprocessSteps) => void;
  reprocessing: boolean;
  /** Opens the file chooser of the PDF upload. */
  onPickPdf: () => void;
  uploading: boolean;
  onCopyCitationKey: (key: string) => void;
  /** Add to library (shown while the paper is not in the library). */
  seed: MakeSeedControl;
}) {
  const links = externalIdLinks(paper.ids);
  const citationKey = paper.citation_key ?? null;
  const more = useRef<HTMLButtonElement>(null);

  return (
    <div className="mt-5 flex flex-wrap items-center gap-2" data-testid="paper-actions">
      <ReadButton paper={paper} />
      <OpenGraphLink paperId={paper.id} className={ACTION_BUTTON} />
      <Button type="button" variant="outline" className={ACTION_BUTTON} onClick={onNote}>
        <PencilIcon aria-hidden />
        Note
      </Button>
      <MakeSeed paper={paper} control={seed} fallbackFocus={() => more.current?.focus()} />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            ref={more}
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
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
