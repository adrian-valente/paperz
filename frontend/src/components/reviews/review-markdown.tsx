/**
 * Markdown renderer for review pages (design §6.8): `react-markdown` + `remark-gfm` (tables,
 * strikethrough) + the `rehypeCitationKeys` plugin, so `[@key]` citations become hover-card links
 * to the paper (see `citations.tsx`). Element styling is hand-rolled (no typography plugin in
 * this repo); `CitationPapersContext` carries the citation-key -> paper lookup.
 */

import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { CitationLinks } from "@/components/reviews/citation-links";
import {
  CITATION_REF_CLASS,
  CitationPapersContext,
  rehypeCitationKeys,
  textOf,
  type PaperListItem,
} from "@/components/reviews/citations";
import { cn } from "@/lib/utils";

/** The `a` override: citation anchors become `CitationLinks`, other links open in a new tab. */
function Anchor({ className, children, href, ...props }: React.ComponentProps<"a">) {
  if (className != null && className.split(/\s+/).includes(CITATION_REF_CLASS)) {
    return <CitationLinks raw={textOf(children)} />;
  }
  const external = href != null && /^https?:\/\//.test(href);
  return (
    <a
      href={href}
      className={cn("text-primary underline underline-offset-2 hover:text-primary/80", className)}
      {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
      {...props}
    >
      {children}
    </a>
  );
}

function Pre({ className, children }: React.ComponentProps<"pre">) {
  return (
    <pre className={cn("my-3 overflow-x-auto rounded-md bg-muted p-3 text-[0.85em]", className)}>
      {children}
    </pre>
  );
}

function Code({ className, children }: React.ComponentProps<"code">) {
  return <code className={cn("rounded bg-muted px-1 py-0.5 font-mono text-[0.85em]", className)}>{children}</code>;
}

const components: Components = {
  a: Anchor,
  h1: ({ className, ...props }) => (
    <h1 className={cn("mt-6 mb-3 text-2xl font-semibold tracking-tight first:mt-0", className)} {...props} />
  ),
  h2: ({ className, ...props }) => (
    <h2 className={cn("mt-6 mb-2 text-xl font-semibold tracking-tight first:mt-0", className)} {...props} />
  ),
  h3: ({ className, ...props }) => (
    <h3 className={cn("mt-5 mb-2 text-lg font-semibold first:mt-0", className)} {...props} />
  ),
  h4: ({ className, ...props }) => (
    <h4 className={cn("mt-4 mb-2 text-base font-semibold first:mt-0", className)} {...props} />
  ),
  p: ({ className, ...props }) => <p className={cn("my-3 leading-7 first:mt-0 last:mb-0", className)} {...props} />,
  ul: ({ className, ...props }) => <ul className={cn("my-3 list-disc pl-6", className)} {...props} />,
  ol: ({ className, ...props }) => <ol className={cn("my-3 list-decimal pl-6", className)} {...props} />,
  li: ({ className, ...props }) => <li className={cn("my-1 leading-7", className)} {...props} />,
  blockquote: ({ className, ...props }) => (
    <blockquote className={cn("my-3 border-l-2 border-border pl-4 text-muted-foreground", className)} {...props} />
  ),
  hr: ({ className, ...props }) => <hr className={cn("my-4 border-border", className)} {...props} />,
  code: Code,
  pre: Pre,
  table: ({ className, ...props }) => (
    <div className="my-3 overflow-x-auto">
      <table className={cn("w-full border-collapse text-sm", className)} {...props} />
    </div>
  ),
  th: ({ className, ...props }) => (
    <th className={cn("border-b border-border px-2 py-1 text-left font-semibold", className)} {...props} />
  ),
  td: ({ className, ...props }) => (
    <td className={cn("border-b border-border px-2 py-1 align-top", className)} {...props} />
  ),
};

/**
 * Render review-page Markdown. `papers` is the citation-key lookup (the label's papers); pass
 * `papers={papersByCitationKey(labelPapers)}`. Unknown keys render as plain text.
 */
export function ReviewMarkdown({
  content,
  papers,
  className,
}: {
  content: string;
  papers?: ReadonlyMap<string, PaperListItem>;
  className?: string;
}) {
  return (
    <CitationPapersContext.Provider value={papers ?? new Map()}>
      <div className={cn("min-w-0 text-sm", className)}>
        <Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeCitationKeys()]} components={components}>
          {content}
        </Markdown>
      </div>
    </CitationPapersContext.Provider>
  );
}
