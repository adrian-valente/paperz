/**
 * Markdown renderer for annotation notes (planning T47): `react-markdown` + `remark-gfm`, no
 * raw HTML (react-markdown never renders raw HTML unless `rehype-raw` is added). Element styling
 * is minimal — notes are short — and links open in a new tab.
 */

import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { cn } from "@/lib/utils";

const components: Components = {
  a: ({ className, href, children, ...props }) => (
    <a
      href={href}
      className={cn("text-primary underline underline-offset-2 hover:text-primary/80", className)}
      target="_blank"
      rel="noopener noreferrer"
      {...props}
    >
      {children}
    </a>
  ),
  p: ({ className, ...props }) => <p className={cn("my-1.5 leading-6 first:mt-0 last:mb-0", className)} {...props} />,
  ul: ({ className, ...props }) => <ul className={cn("my-1.5 list-disc pl-5", className)} {...props} />,
  ol: ({ className, ...props }) => <ol className={cn("my-1.5 list-decimal pl-5", className)} {...props} />,
  li: ({ className, ...props }) => <li className={cn("my-0.5 leading-6", className)} {...props} />,
  blockquote: ({ className, ...props }) => (
    <blockquote className={cn("my-1.5 border-l-2 border-border pl-3 text-muted-foreground", className)} {...props} />
  ),
  code: ({ className, ...props }) => (
    <code className={cn("rounded bg-muted px-1 py-0.5 font-mono text-[0.85em]", className)} {...props} />
  ),
  pre: ({ className, ...props }) => (
    <pre className={cn("my-1.5 overflow-x-auto rounded-md bg-muted p-2 text-[0.85em]", className)} {...props} />
  ),
};

/** Render an annotation note (Markdown). Raw HTML in the note is not rendered. */
export function NoteMarkdown({ content, className }: { content: string; className?: string }) {
  return (
    <div className={cn("min-w-0 text-sm", className)} data-testid="annotation-note">
      <Markdown remarkPlugins={[remarkGfm]} components={components}>
        {content}
      </Markdown>
    </div>
  );
}
