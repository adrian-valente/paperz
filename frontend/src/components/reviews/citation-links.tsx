/**
 * Rendered citations of a review page (A7, slide 09). `[@key]` reads author–year in parentheses,
 * "(Olovsson et al., 2005)", the name and year a link to the paper with a card on hover or
 * keyboard focus: the paper's type, year and unusual status, its title, authors and venue, the
 * first lines of its TL;DR (loaded when the card opens), "Open paper" (and "Read" when it has a
 * PDF) and its citation key. Groups read "(A, 2019; B et al., 2020)". A key no paper resolves
 * reads as plain text ("Olovsson, 2005" from the key), never a broken link; a group none of whose
 * keys resolves or parses stays the raw `[@…]` text.
 *
 * The card is a non-modal popover anchored on the link, opened after a short hover or at once on
 * focus. Keyboard: Tab (or ↓) from the citation moves into the card, Tab past its last action
 * leaves it to whatever follows the citation, Shift+Tab from its first action returns to the
 * citation, Esc closes it.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { BookOpen } from "lucide-react";
import { Fragment, useContext, useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import { ApiRequestError, type PaperDetail } from "@/components/papers/use-papers";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { TypeTag } from "@/components/primitives/type-tag";
import { unresolvedCitationLabel, parseCitationKey } from "@/components/reviews/author-year";
import {
  CitationPapersContext,
  parseCitationGroupTokens,
  type PaperListItem,
} from "@/components/reviews/citations";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { RowExceptionTag } from "@/routes/library/paper-row";
import { authorsLine, hasPdf, rowException } from "@/routes/library/reading-row-model";

/** Hover delays (ms): the card waits for a deliberate hover and lingers while the pointer crosses to it. */
const OPEN_DELAY = 280;
const CLOSE_DELAY = 160;

const FOCUSABLE = "a[href], button:not([disabled]), [tabindex]:not([tabindex='-1'])";

/** Focusable elements of the document, in tab order (positive tabindex is not used in the app). */
function tabbables(): HTMLElement[] {
  return Array.from(document.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (element) => !element.hasAttribute("disabled") && element.getAttribute("aria-hidden") !== "true",
  );
}

/** The paper detail, fetched only once the card is open (the TL;DR; shared with the paper page's cache). */
function usePaperDetailWhenOpen(paperId: string, open: boolean) {
  return useQuery({
    queryKey: queryKeys.papers.detail(paperId),
    enabled: open,
    staleTime: 60_000,
    queryFn: async (): Promise<PaperDetail> => {
      const { data, error, response } = await api.GET("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: paperId } },
      });
      if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
      return data;
    },
  });
}

const CARD_ACTION =
  "inline-flex h-7 items-center gap-1.5 rounded-sm px-2.5 text-[0.78125rem] font-[560] whitespace-nowrap outline-none focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-3.5";

/** The card's body: meta line, title, authors · venue, TL;DR, actions and key. */
export function CitationCard({
  paper,
  citationKey,
  open,
}: {
  paper: PaperListItem;
  citationKey: string;
  open: boolean;
}) {
  const detail = usePaperDetailWhenOpen(paper.id, open);
  const exception = rowException(paper);
  const tldr = detail.data?.summary?.tldr?.trim() ?? "";
  const authors = authorsLine(paper.authors);
  const byline = [authors, paper.venue].filter((part) => part != null && part !== "").join(" · ");
  return (
    <div className="flex flex-col text-[0.8125rem] leading-[19px]">
      <div className="flex items-center gap-2 whitespace-nowrap">
        <TypeTag type={paper.primary_type} />
        {paper.year != null && <span className="text-xs text-ink-2">· {paper.year}</span>}
        <span className="flex-1" />
        {exception !== null && <RowExceptionTag exception={exception} />}
      </div>
      <p className="mt-2 line-clamp-3 font-serif text-base leading-[22px] font-semibold text-ink">
        {paper.title ?? "Untitled paper"}
      </p>
      {byline !== "" && <p className="mt-1 line-clamp-2 text-[0.78125rem] text-ink-2">{byline}</p>}
      {detail.isPending && open ? (
        <div aria-hidden className="mt-2 flex flex-col gap-1.5 motion-safe:animate-pulse">
          <SkeletonBlock className="h-3 w-[92%]" />
          <SkeletonBlock className="h-3 w-[70%]" />
        </div>
      ) : tldr !== "" ? (
        <p className="mt-2 line-clamp-2 font-serif text-[0.90625rem] leading-[21px] text-ink">
          <span className="sr-only">TL;DR: </span>
          {tldr}
        </p>
      ) : null}
      <div className="mt-3 flex items-center gap-2">
        <Link
          to="/papers/$paperId"
          params={{ paperId: paper.id }}
          className={cn(CARD_ACTION, "bg-primary text-primary-foreground hover:bg-accent-hover")}
        >
          Open paper
        </Link>
        {hasPdf(paper) && (
          <Link
            to="/papers/$paperId/read"
            params={{ paperId: paper.id }}
            className={cn(CARD_ACTION, "bg-surface text-ink shadow-sm hover:bg-surface-2 [&_svg]:text-ink-2")}
          >
            <BookOpen aria-hidden />
            Read
          </Link>
        )}
        <span className="flex-1" />
        <span className="truncate font-mono text-[0.6875rem] text-ink-2" title="Citation key">
          @{citationKey}
        </span>
      </div>
    </div>
  );
}

/** A resolved citation: the author–year link to the paper, with its card. */
export function CitationPaperLink({
  citationKey,
  paper,
  label,
}: {
  citationKey: string;
  paper: PaperListItem;
  label: string;
}) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLAnchorElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const timer = useRef<number | undefined>(undefined);
  // Focus that returns to the citation (Esc, Shift+Tab) must not reopen the card.
  const quietFocus = useRef(false);
  const cardId = useId();

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const later = (next: boolean, delay: number) => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setOpen(next), delay);
  };
  const cancel = () => window.clearTimeout(timer.current);
  const focusTrigger = () => {
    quietFocus.current = true;
    triggerRef.current?.focus();
    quietFocus.current = false;
  };

  const cardFocusables = (): HTMLElement[] =>
    Array.from(contentRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []);

  const onTriggerKeyDown = (event: KeyboardEvent<HTMLAnchorElement>) => {
    if (!open || event.altKey || event.ctrlKey || event.metaKey) return;
    if ((event.key === "Tab" && !event.shiftKey) || event.key === "ArrowDown") {
      const first = cardFocusables()[0];
      if (first === undefined) return;
      event.preventDefault();
      cancel();
      first.focus();
    }
  };

  const onCardKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Tab") return;
    const items = cardFocusables();
    const index = items.indexOf(document.activeElement as HTMLElement);
    if (event.shiftKey && index === 0) {
      event.preventDefault();
      focusTrigger();
    } else if (!event.shiftKey && index === items.length - 1) {
      // Leave the card to whatever follows the citation in the page.
      event.preventDefault();
      const order = tabbables();
      const trigger = triggerRef.current;
      const next = trigger === null ? undefined : order[order.indexOf(trigger) + 1];
      setOpen(false);
      if (next !== undefined) next.focus();
      else focusTrigger();
    }
  };

  const leavesBoth = (target: EventTarget | null) =>
    !(target instanceof Node) ||
    (!(contentRef.current?.contains(target) ?? false) && !(triggerRef.current?.contains(target) ?? false));

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverAnchor asChild>
        <Link
          ref={triggerRef}
          to="/papers/$paperId"
          params={{ paperId: paper.id }}
          data-citation-key={citationKey}
          aria-describedby={open ? cardId : undefined}
          className={cn(
            "rounded-[4px] whitespace-nowrap text-accent-text underline decoration-accent-text decoration-dotted underline-offset-[3px] outline-none transition-colors duration-(--duration-fast) focus-visible:ring-2 focus-visible:ring-ring/60",
            open && "bg-accent-soft no-underline",
          )}
          onPointerEnter={(event) => {
            if (event.pointerType === "mouse") later(true, OPEN_DELAY);
          }}
          onPointerLeave={(event) => {
            if (event.pointerType === "mouse") later(false, CLOSE_DELAY);
          }}
          onFocus={() => {
            if (quietFocus.current) return;
            cancel();
            setOpen(true);
          }}
          onBlur={(event) => {
            if (leavesBoth(event.relatedTarget)) later(false, CLOSE_DELAY);
          }}
          onKeyDown={onTriggerKeyDown}
        >
          {label}
        </Link>
      </PopoverAnchor>
      <PopoverContent
        ref={contentRef}
        id={cardId}
        side="bottom"
        align="start"
        sideOffset={6}
        collisionPadding={12}
        aria-label={`About ${paper.title ?? "this paper"}`}
        className="w-[min(24.5rem,calc(100vw-1.5rem))] rounded-lg border-0 bg-popover px-4 py-3.5 font-sans text-ink shadow-md"
        onOpenAutoFocus={(event) => event.preventDefault()}
        onCloseAutoFocus={(event) => event.preventDefault()}
        onFocusOutside={(event) => {
          if (!leavesBoth(event.target)) event.preventDefault();
        }}
        onEscapeKeyDown={() => {
          if (contentRef.current?.contains(document.activeElement) === true) focusTrigger();
        }}
        onPointerEnter={cancel}
        onPointerLeave={(event) => {
          if (event.pointerType === "mouse") later(false, CLOSE_DELAY);
        }}
        onFocusCapture={cancel}
        onBlur={(event) => {
          if (leavesBoth(event.relatedTarget)) later(false, CLOSE_DELAY);
        }}
        onKeyDown={onCardKeyDown}
      >
        <CitationCard paper={paper} citationKey={citationKey} open={open} />
      </PopoverContent>
    </Popover>
  );
}

/** A key no paper resolves: plain text, its key in the tooltip. */
function UnresolvedCitation({ citationKey }: { citationKey: string }) {
  return (
    <span className="text-ink-2" title={`@${citationKey} is not one of this label's papers`}>
      {unresolvedCitationLabel(citationKey)}
    </span>
  );
}

/**
 * One citation group: "(" + each key, resolved ones as links with their card, others as plain
 * text, separated by "; " + ")". The raw `[@…]` when nothing in it resolves or reads as a key.
 */
export function CitationLinks({ raw }: { raw: string }) {
  const { papers, labels } = useContext(CitationPapersContext);
  const match = /^\[@([^[]+)\]$/.exec(raw);
  const keys = (match ? parseCitationGroupTokens(match[1] ?? "") : []).flatMap((token) =>
    token.type === "key" ? [token.key] : [],
  );
  const readable = keys.some((key) => papers.has(key) || parseCitationKey(key) !== null);
  if (keys.length === 0 || !readable) return <>{raw}</>;
  return (
    <span className="citation">
      (
      {keys.map((key, index) => {
        const paper = papers.get(key);
        return (
          <Fragment key={`${key}-${index}`}>
            {index > 0 && "; "}
            {paper === undefined ? (
              <UnresolvedCitation citationKey={key} />
            ) : (
              <CitationPaperLink citationKey={key} paper={paper} label={labels.get(key) ?? unresolvedCitationLabel(key)} />
            )}
          </Fragment>
        );
      })}
      )
    </span>
  );
}
