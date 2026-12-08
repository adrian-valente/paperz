/**
 * Markdown renderer for review pages (design §6.8; A7, slide 09): `react-markdown` + `remark-gfm`
 * (tables, strikethrough) + the `rehypeCitationKeys` plugin, so `[@key]` citations become
 * author–year links with a paper card (`citation-links.tsx`), and `rehypeHeadingIds` (heading
 * ids for the table of contents). Raw HTML is never rendered.
 *
 * The `article` variant typesets the review as an essay: the reading serif at 17/28, headings in
 * the serif, lists and quotations at the same measure (the column sets it). `compact` is the
 * editor's preview at the same rhythm, one step smaller.
 *
 * Citations resolve through `papers` (the label's papers). With `resolveMissing`, keys outside it
 * are looked up in the library (`GET /papers?q=<surname> <year>`, the exact key among the
 * answers; at most `MAX_MISSING_LOOKUPS` keys), so a paper that left the label still links.
 */

import { useQueries } from "@tanstack/react-query";
import { useMemo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { unwrap, type PaperListResponse } from "@/components/papers/use-papers";
import { citationLabels, parseCitationKey } from "@/components/reviews/author-year";
import { CitationLinks } from "@/components/reviews/citation-links";
import {
  CITATION_REF_CLASS,
  CitationPapersContext,
  citationKeysIn,
  rehypeCitationKeys,
  rehypeHeadingIds,
  textOf,
  type CitationLookup,
  type PaperListItem,
} from "@/components/reviews/citations";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";

/** Keys outside the label looked up per page (a review cites its own label's papers). */
export const MAX_MISSING_LOOKUPS = 12;

/** The `a` override: citation anchors become `CitationLinks`, other links open in a new tab. */
function Anchor({
  className,
  children,
  href,
  node: _node,
  ...props
}: React.ComponentProps<"a"> & { node?: unknown }) {
  if (className != null && className.split(/\s+/).includes(CITATION_REF_CLASS)) {
    return <CitationLinks raw={textOf(children)} />;
  }
  const external = href != null && /^https?:\/\//.test(href);
  return (
    <a
      href={href}
      className={cn("text-accent-text underline decoration-1 underline-offset-[3px] hover:decoration-2", className)}
      {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
      {...props}
    >
      {children}
    </a>
  );
}

function Pre({ className, children }: React.ComponentProps<"pre">) {
  return (
    <pre
      className={cn(
        "my-4 overflow-x-auto rounded-md bg-surface-2 p-3 font-mono text-[0.8125rem] leading-5 [&_code]:bg-transparent [&_code]:p-0",
        className,
      )}
    >
      {children}
    </pre>
  );
}

function Code({ className, children }: React.ComponentProps<"code">) {
  return (
    <code className={cn("rounded-[4px] bg-surface-2 px-1 py-0.5 font-mono text-[0.82em]", className)}>{children}</code>
  );
}

/** Headings: the serif, `scroll-mt` so a heading reached from the contents clears the top. */
const HEADING = "scroll-mt-6 font-serif font-semibold tracking-[-0.005em] text-ink text-balance first:mt-0";

const components: Components = {
  a: Anchor,
  // The page's own title is the h1: a review's top-level heading reads as a section heading.
  h1: ({ className, node: _node, ...props }) => (
    <h2 className={cn(HEADING, "mt-7 mb-2 text-[1.3125rem] leading-[27px]", className)} {...props} />
  ),
  h2: ({ className, node: _node, ...props }) => (
    <h2 className={cn(HEADING, "mt-6 mb-2 text-[1.25rem] leading-[26px]", className)} {...props} />
  ),
  h3: ({ className, node: _node, ...props }) => (
    <h3 className={cn(HEADING, "mt-5 mb-1.5 text-[1.0625rem] leading-[24px]", className)} {...props} />
  ),
  h4: ({ className, node: _node, ...props }) => (
    <h4 className={cn(HEADING, "mt-4 mb-1 text-[1rem] leading-[24px] italic", className)} {...props} />
  ),
  p: ({ className, node: _node, ...props }) => <p className={cn("mt-0 mb-3 text-pretty", className)} {...props} />,
  ul: ({ className, node: _node, ...props }) => (
    <ul className={cn("mt-0 mb-3 list-disc pl-6 marker:text-ink-3", className)} {...props} />
  ),
  ol: ({ className, node: _node, ...props }) => (
    <ol className={cn("mt-0 mb-3 list-decimal pl-6 marker:text-ink-2", className)} {...props} />
  ),
  li: ({ className, node: _node, ...props }) => (
    <li className={cn("mb-1 pl-1 [&>ol]:mt-1 [&>ol]:mb-1 [&>p]:mb-1 [&>ul]:mt-1 [&>ul]:mb-1", className)} {...props} />
  ),
  blockquote: ({ className, node: _node, ...props }) => (
    <blockquote
      className={cn("my-4 border-l-2 border-line-strong pl-4 text-ink-2 italic [&>p:last-child]:mb-0", className)}
      {...props}
    />
  ),
  hr: ({ className, node: _node, ...props }) => (
    <hr className={cn("mx-auto my-6 w-24 border-line-strong", className)} {...props} />
  ),
  code: Code,
  pre: Pre,
  strong: ({ className, node: _node, ...props }) => <strong className={cn("font-semibold", className)} {...props} />,
  table: ({ className, node: _node, ...props }) => (
    <div className="my-4 overflow-x-auto">
      <table className={cn("w-full border-collapse font-sans text-[0.8125rem] leading-5", className)} {...props} />
    </div>
  ),
  th: ({ className, node: _node, ...props }) => (
    <th className={cn("border-b border-line-strong px-2 py-1.5 text-left font-semibold", className)} {...props} />
  ),
  td: ({ className, node: _node, ...props }) => (
    <td className={cn("border-b border-line px-2 py-1.5 align-top", className)} {...props} />
  ),
};

/** Papers found in the library for cited keys that are not among `papers` (see the module doc). */
function useMissingCitationPapers(
  content: string,
  papers: ReadonlyMap<string, PaperListItem>,
  enabled: boolean,
): PaperListItem[] {
  const missing = useMemo(
    () =>
      enabled
        ? citationKeysIn(content)
            .filter((key) => !papers.has(key))
            .flatMap((key) => {
              const parsed = parseCitationKey(key);
              return parsed === null ? [] : [{ key, q: `${parsed.surname} ${parsed.year}` }];
            })
            .slice(0, MAX_MISSING_LOOKUPS)
        : [],
    [content, papers, enabled],
  );
  const results = useQueries({
    queries: missing.map(({ key, q }) => ({
      queryKey: queryKeys.papers.list({ citationKey: key }),
      staleTime: 5 * 60_000,
      retry: false,
      queryFn: async (): Promise<PaperListItem | null> => {
        const body = await unwrap<PaperListResponse>(api.GET("/api/v1/papers", { params: { query: { q, limit: 50 } } }));
        return body.items.find((item) => item.citation_key === key) ?? null;
      },
    })),
  });
  return results.flatMap((result) => (result.data != null ? [result.data] : []));
}

/**
 * Render review-page Markdown. `papers` is the citation-key lookup (the label's papers); pass
 * `papers={papersByCitationKey(labelPapers)}`.
 */
export function ReviewMarkdown({
  content,
  papers,
  variant = "article",
  resolveMissing = false,
  className,
}: {
  content: string;
  papers?: ReadonlyMap<string, PaperListItem>;
  variant?: "article" | "compact";
  resolveMissing?: boolean;
  className?: string;
}) {
  const known = useMemo(() => papers ?? new Map<string, PaperListItem>(), [papers]);
  const found = useMissingCitationPapers(content, known, resolveMissing);
  const lookup = useMemo<CitationLookup>(() => {
    const all = new Map(known);
    for (const paper of found) {
      if (paper.citation_key != null && !all.has(paper.citation_key)) all.set(paper.citation_key, paper);
    }
    return { papers: all, labels: citationLabels(all) };
  }, [known, found]);
  return (
    <CitationPapersContext.Provider value={lookup}>
      <div
        className={cn(
          "min-w-0 font-serif text-ink",
          variant === "article" ? "text-reading" : "text-[0.96875rem] leading-[25px]",
          className,
        )}
      >
        <Markdown
          remarkPlugins={[remarkGfm]}
          rehypePlugins={[rehypeCitationKeys(), rehypeHeadingIds()]}
          components={components}
        >
          {content}
        </Markdown>
      </div>
    </CitationPapersContext.Provider>
  );
}
