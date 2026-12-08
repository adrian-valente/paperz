/**
 * The review as an article (A7, slide 09): the page's Markdown typeset as an essay
 * (`ReviewMarkdown`, the column sets the ~70-character measure), with author–year citations and
 * their cards, and — when the review has more than `TOC_MIN_HEADINGS` headings — a small table
 * of contents in the right margin of a wide window (sticky, the current section marked).
 *
 * Live swap: a new revision (an SSE `review.updated` refetches the page) replaces the text in
 * place (`SwapInPlace`). The block the reader is looking at is found again after the swap (by its
 * section's heading id and its position in that section) and the page is scrolled by the
 * difference before paint, so the text under the reader's eye does not move; the new text fades
 * in from 60 % (opacity only; a 120 ms fade under reduced motion).
 */

import { Component, createRef, useCallback, useEffect, useState, type ReactNode } from "react";

import { scrollByInstant, scrollContainerOf, viewportRect } from "@/components/primitives/dom";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import type { PaperListItem } from "@/components/reviews/citations";
import { ReviewMarkdown } from "@/components/reviews/review-markdown";
import { DURATION, EASING, prefersReducedMotion } from "@/lib/motion";
import { cn } from "@/lib/utils";

/** A table of contents only for reviews with more headings than this. */
export const TOC_MIN_HEADINGS = 5;

interface ScrollAnchor {
  /** The id of the section heading at or before the anchored block (null: before any heading). */
  headingId: string | null;
  /** The block's position after that heading (0 = the heading itself). */
  offset: number;
  /** The block's top, in client coordinates, before the swap. */
  top: number;
}

/** The rendered blocks (headings, paragraphs, lists…) of the Markdown root. */
function blocksOf(article: HTMLElement): HTMLElement[] {
  const root = article.firstElementChild;
  return root === null ? [] : Array.from(root.children).filter((child): child is HTMLElement => child instanceof HTMLElement);
}

const isHeading = (element: Element) => /^H[1-6]$/.test(element.tagName) && element.id !== "";

/** The block at the top of the viewport, when the article starts above it (else nothing moves). */
function captureAnchor(article: HTMLElement | null): ScrollAnchor | null {
  if (article === null) return null;
  const viewTop = viewportRect(scrollContainerOf(article)).top;
  if (article.getBoundingClientRect().top >= viewTop) return null;
  let headingId: string | null = null;
  let offset = 0;
  for (const block of blocksOf(article)) {
    if (isHeading(block)) {
      headingId = block.id;
      offset = 0;
    } else {
      offset += 1;
    }
    const rect = block.getBoundingClientRect();
    if (rect.bottom > viewTop) return { headingId, offset, top: rect.top };
  }
  return null;
}

function restoreAnchor(article: HTMLElement | null, anchor: ScrollAnchor): void {
  if (article === null) return;
  const blocks = blocksOf(article);
  const start = anchor.headingId === null ? 0 : blocks.findIndex((block) => block.id === anchor.headingId);
  if (start === -1) return;
  const base = anchor.headingId === null ? anchor.offset - 1 : anchor.offset;
  const target = blocks[Math.min(start + Math.max(base, 0), blocks.length - 1)];
  if (target === undefined) return;
  scrollByInstant(scrollContainerOf(article), Math.round(target.getBoundingClientRect().top - anchor.top));
}

interface Heading {
  id: string;
  text: string;
  level: number;
}

/** The right-margin contents: the review's headings, the current one marked. */
function ReviewContents({ headings }: { headings: Heading[] }) {
  const [current, setCurrent] = useState<string | null>(null);
  useEffect(() => {
    let frame = 0;
    const update = () => {
      frame = 0;
      let active: string | null = null;
      for (const heading of headings) {
        const element = document.getElementById(heading.id);
        if (element !== null && element.getBoundingClientRect().top < 120) active = heading.id;
      }
      setCurrent(active);
    };
    const onScroll = () => {
      if (frame === 0) frame = window.requestAnimationFrame(update);
    };
    update();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      if (frame !== 0) window.cancelAnimationFrame(frame);
    };
  }, [headings]);

  return (
    <nav
      aria-label="Review contents"
      className="absolute top-0 left-[calc(100%+3rem)] hidden h-full w-48 @min-[68rem]/label:block"
    >
      <div className="sticky top-6">
        <p className="caps mb-2">Contents</p>
        <ol className="flex flex-col gap-0.5 border-l border-line">
          {headings.map((heading) => (
            <li key={heading.id}>
              <a
                href={`#${heading.id}`}
                aria-current={heading.id === current ? "location" : undefined}
                onClick={(event) => {
                  event.preventDefault();
                  const target = document.getElementById(heading.id);
                  if (target === null) return;
                  target.scrollIntoView({ block: "start", behavior: prefersReducedMotion() ? "auto" : "smooth" });
                  target.setAttribute("tabindex", "-1");
                  target.focus({ preventScroll: true });
                }}
                className={cn(
                  "-ml-px block border-l-2 border-transparent py-1 pr-2 text-[0.78125rem] leading-[17px] text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60",
                  heading.level > 2 ? "pl-6" : "pl-3",
                  heading.id === current && "border-accent-text font-[560] text-ink",
                )}
              >
                <span className="line-clamp-2">{heading.text}</span>
              </a>
            </li>
          ))}
        </ol>
      </div>
    </nav>
  );
}

/** The rendered headings of the article (its table of contents). */
function readHeadings(article: HTMLElement): Heading[] {
  return Array.from(article.querySelectorAll<HTMLElement>("h2[id], h3[id]")).map((element) => ({
    id: element.id,
    text: element.textContent ?? "",
    level: element.tagName === "H3" ? 3 : 2,
  }));
}

const sameHeadings = (a: readonly Heading[], b: readonly Heading[]) =>
  a.length === b.length && a.every((heading, index) => heading.id === b[index]?.id && heading.text === b[index]?.text);

interface SwapInPlaceProps {
  /** The text shown; a new one is a swap. */
  content: string;
  /** After the first render and after every swap, with the rendered article. */
  onRendered: (article: HTMLElement) => void;
  children: ReactNode;
}

/**
 * Keeps the reader's place across a swap of the text: the snapshot before the DOM changes
 * (`getSnapshotBeforeUpdate`, which only class components have) notes the block at the top of the
 * viewport; after the update the page is scrolled back to it, before paint, and the new text
 * fades in.
 */
class SwapInPlace extends Component<SwapInPlaceProps> {
  private readonly article = createRef<HTMLDivElement>();

  componentDidMount(): void {
    if (this.article.current !== null) this.props.onRendered(this.article.current);
  }

  getSnapshotBeforeUpdate(previous: SwapInPlaceProps): ScrollAnchor | "top" | null {
    if (previous.content === this.props.content) return null;
    return captureAnchor(this.article.current) ?? "top";
  }

  componentDidUpdate(_previous: SwapInPlaceProps, _state: unknown, snapshot: ScrollAnchor | "top" | null): void {
    const article = this.article.current;
    if (snapshot === null || article === null) return;
    if (snapshot !== "top") restoreAnchor(article, snapshot);
    if (typeof article.animate === "function") {
      const reduced = prefersReducedMotion();
      article.animate([{ opacity: 0.6 }, { opacity: 1 }], {
        duration: reduced ? DURATION.fast : DURATION.base,
        easing: reduced ? EASING.linear : EASING.out,
      });
    }
    this.props.onRendered(article);
  }

  render(): ReactNode {
    return (
      <div ref={this.article} data-testid="review-article">
        {this.props.children}
      </div>
    );
  }
}

export function ReviewArticle({
  content,
  papers,
}: {
  content: string;
  papers: ReadonlyMap<string, PaperListItem>;
}) {
  const [headings, setHeadings] = useState<Heading[]>([]);
  const onRendered = useCallback((article: HTMLElement) => {
    const next = readHeadings(article);
    setHeadings((current) => (sameHeadings(current, next) ? current : next));
  }, []);

  return (
    <div className="relative">
      <SwapInPlace content={content} onRendered={onRendered}>
        <ReviewMarkdown content={content} papers={papers} resolveMissing />
      </SwapInPlace>
      {headings.length >= TOC_MIN_HEADINGS && <ReviewContents headings={headings} />}
    </div>
  );
}

/** The article's loading shape: a heading and paragraphs of serif lines. */
export function ReviewArticleSkeleton({ label = "Loading the review", lines = 9 }: { label?: string; lines?: number }) {
  const widths = [96, 92, 98, 88, 94, 61, 97, 90, 72, 95, 86, 54];
  return (
    <div role="status" aria-label={label} aria-busy className="flex flex-col motion-safe:animate-pulse">
      <SkeletonBlock className="h-4.5 w-56" />
      <div className="mt-4 flex flex-col gap-[13px]">
        {Array.from({ length: lines }, (_, index) => (
          <SkeletonBlock
            key={index}
            className={cn("h-3", index === 5 && "mb-4")}
            style={{ width: `${widths[index % widths.length] ?? 90}%` }}
          />
        ))}
      </div>
    </div>
  );
}
