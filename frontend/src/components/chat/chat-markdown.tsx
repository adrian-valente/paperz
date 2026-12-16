/**
 * The Markdown renderer of a chat answer (sprint 7): `react-markdown` + `remark-gfm`, with the
 * citation groups `[@…]` turned into chips (`chat-citations.tsx`, through the
 * `rehypeChatCitations` plugin below, the review-page pattern) and `> [!GENERAL]` blockquotes
 * rendered as a "General knowledge — not from your papers" callout (harness rule 10).
 *
 * Raw HTML is never rendered (react-markdown escapes it) and images are never loaded — no image
 * from an external URL can leak: an `img` renders as a muted `[image]` mark with its alt text.
 */

import { useRouter } from "@tanstack/react-router";
import { cloneElement, createContext, isValidElement, useContext, useMemo, type ReactNode } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { CitationGroup, splitChatCitations } from "@/components/chat/chat-citations";
import type { ChatCitationOut } from "@/components/chat/chat-api";
import { textOf } from "@/components/reviews/citations";
import { cn } from "@/lib/utils";

/** What the rendered citations resolve against: the message's `citations` map; null while streaming. */
export interface ChatCitationContextValue {
  citations: Record<string, ChatCitationOut> | null;
}

export const ChatCitationsContext = createContext<ChatCitationContextValue>({ citations: null });

// --------------------------------------------------------------------------- rehype plugin

/** Minimal structural view of the hast nodes the plugin touches (`@types/hast` is not a direct dep). */
interface HastNode {
  type: string;
  value?: string;
  tagName?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

/** Elements whose text must never become a citation chip. */
const SKIP_TAGS = new Set(["pre", "code", "script", "style", "textarea"]);

/** The class that marks a rewritten citation anchor; the `a` override below intercepts it. */
export const CHAT_CITATION_CLASS = "chat-citation";

function citationAnchorNode(raw: string): HastNode {
  return {
    type: "element",
    tagName: "a",
    properties: { className: [CHAT_CITATION_CLASS] },
    children: [{ type: "text", value: raw }],
  };
}

function walk(node: HastNode, transform: boolean): void {
  if (node.type === "element" && node.tagName != null && SKIP_TAGS.has(node.tagName)) return;
  const children = node.children;
  if (children == null) return;
  // Inside an existing link the text stays plain (no nested anchors).
  const childTransform = transform && node.tagName !== "a";
  for (let i = 0; i < children.length; i += 1) {
    const child = children[i];
    if (child == null) continue;
    if (childTransform && child.type === "text" && typeof child.value === "string") {
      const segments = splitChatCitations(child.value);
      if (!segments.some((segment) => segment.type === "citation")) continue;
      const replacement: HastNode[] = segments.map((segment) =>
        segment.type === "citation" ? citationAnchorNode(segment.raw) : { type: "text", value: segment.text },
      );
      children.splice(i, 1, ...replacement);
      i += replacement.length - 1;
    } else {
      walk(child, childTransform);
    }
  }
}

type RehypePlugin = NonNullable<React.ComponentProps<typeof Markdown>["rehypePlugins"]>[number];

/** rehype plugin: rewrite `[@…]` text nodes into `<a class="chat-citation">` elements. */
export function rehypeChatCitations(): RehypePlugin {
  const attacher = () => {
    return (tree: HastNode) => {
      walk(tree, true);
    };
  };
  return attacher as unknown as RehypePlugin;
}

// --------------------------------------------------------------------------- components

/** The `a` override: citation anchors become `CitationGroup`; external links open in a new tab
 * (`noopener noreferrer`), same-origin links go through the router (no app reload). */
function Anchor({
  className,
  children,
  href,
  node: _node,
  ...props
}: React.ComponentProps<"a"> & { node?: unknown }) {
  const { citations } = useContext(ChatCitationsContext);
  const router = useRouter();
  if (className != null && className.split(/\s+/).includes(CHAT_CITATION_CLASS)) {
    return <CitationGroup raw={textOf(children)} citations={citations} />;
  }
  const linkClass = cn("text-accent-text underline decoration-1 underline-offset-[3px] hover:decoration-2", className);
  // Blanked or missing href (e.g. a stripped `javascript:` URL): plain text, never a link.
  if (href == null || href.trim() === "") {
    return (
      <span className={linkClass} {...props}>
        {children}
      </span>
    );
  }
  // In-page anchors (#methods, footnote refs) stay with the browser — they work in place.
  if (href.startsWith("#")) {
    return (
      <a href={href} className={linkClass} {...props}>
        {children}
      </a>
    );
  }
  // External means another origin — resolved against the current URL (not the site root), so
  // protocol-relative (`//host`), any scheme case, and relative paths are classified correctly.
  let external: boolean;
  let sameOriginHref: string | null = null;
  try {
    const url = new URL(href, window.location.href);
    external = url.origin !== window.location.origin;
    if (!external) sameOriginHref = `${url.pathname}${url.search}${url.hash}`;
  } catch {
    external = true; // unparseable: never navigate the app to it
  }
  if (external) {
    return (
      <a href={href} target="_blank" rel="noopener noreferrer" className={linkClass} {...props}>
        {children}
      </a>
    );
  }
  return (
    <a
      href={sameOriginHref ?? href}
      className={linkClass}
      onClick={(event) => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (sameOriginHref !== null) void router.navigate({ href: sameOriginHref });
      }}
      {...props}
    >
      {children}
    </a>
  );
}

/** The marker of a general-knowledge block: `> [!GENERAL] …`. */
const GENERAL_MARKER = "[!GENERAL]";

/** Remove the first occurrence of `marker` from a React node tree (the `[!GENERAL]` prefix). */
function stripMarker(node: ReactNode, marker: string): ReactNode {
  if (typeof node === "string") return node.startsWith(marker) ? node.slice(marker.length) : node.replace(marker, "");
  if (Array.isArray(node)) return node.map((child) => stripMarker(child, marker));
  if (isValidElement(node)) {
    const props = node.props as { children?: ReactNode };
    return cloneElement(node, undefined, stripMarker(props.children, marker));
  }
  return node;
}

/** `> [!GENERAL] …` renders as a callout; any other blockquote stays a quote. */
function Blockquote({ children, node: _node, ...props }: React.ComponentProps<"blockquote"> & { node?: unknown }) {
  // react-markdown joins the children with newlines, so the marker may sit behind one.
  const text = textOf(children).trimStart();
  if (text.startsWith(GENERAL_MARKER)) {
    return (
      <aside
        className="my-3 rounded-md border border-line bg-surface-2 px-3 py-2.5"
        data-general-knowledge
        aria-label="General knowledge, not from your papers"
      >
        <p className="caps text-ink-2">General knowledge</p>
        <p className="mb-1 text-xs text-ink-2">Not from your papers</p>
        <div className="text-[0.90625rem] text-ink [&>p]:mb-1 [&>p:last-child]:mb-0">
          {stripMarker(children, GENERAL_MARKER)}
        </div>
      </aside>
    );
  }
  return (
    <blockquote className="my-3 border-l-2 border-line-strong pl-4 text-ink-2 [&>p:last-child]:mb-0" {...props}>
      {children}
    </blockquote>
  );
}

/** No images from the answer (or an external URL): a muted mark with the alt text. */
function Image({ alt }: { alt?: string }) {
  return <span className="rounded-[4px] bg-surface-2 px-1 py-0.5 text-xs text-ink-2">[image{alt != null && alt !== "" ? `: ${alt}` : ""}]</span>;
}

const components: Components = {
  a: Anchor,
  blockquote: Blockquote,
  img: Image,
  h1: ({ className, node: _node, ...props }) => (
    <h3 className={cn("mt-4 mb-1.5 text-[1.0625rem] leading-6 font-semibold text-ink first:mt-0", className)} {...props} />
  ),
  h2: ({ className, node: _node, ...props }) => (
    <h3 className={cn("mt-4 mb-1.5 text-[1rem] leading-6 font-semibold text-ink first:mt-0", className)} {...props} />
  ),
  h3: ({ className, node: _node, ...props }) => (
    <h4 className={cn("mt-3 mb-1 text-[0.9375rem] leading-6 font-semibold text-ink first:mt-0", className)} {...props} />
  ),
  h4: ({ className, node: _node, ...props }) => (
    <h4 className={cn("mt-3 mb-1 text-[0.90625rem] leading-6 font-semibold text-ink first:mt-0", className)} {...props} />
  ),
  p: ({ className, node: _node, ...props }) => <p className={cn("mb-2.5 text-pretty last:mb-0", className)} {...props} />,
  ul: ({ className, node: _node, ...props }) => (
    <ul className={cn("mb-2.5 list-disc pl-5 marker:text-ink-3 last:mb-0", className)} {...props} />
  ),
  ol: ({ className, node: _node, ...props }) => (
    <ol className={cn("mb-2.5 list-decimal pl-5 marker:text-ink-2 last:mb-0", className)} {...props} />
  ),
  li: ({ className, node: _node, ...props }) => <li className={cn("mb-1 pl-0.5 [&>p]:mb-1", className)} {...props} />,
  code: ({ className, node: _node, ...props }) => (
    <code className={cn("rounded-[4px] bg-surface-2 px-1 py-0.5 font-mono text-[0.82em]", className)} {...props} />
  ),
  pre: ({ className, node: _node, ...props }) => (
    <pre
      className={cn(
        "mb-2.5 overflow-x-auto rounded-md bg-surface-2 p-3 font-mono text-[0.8125rem] leading-5 [&_code]:bg-transparent [&_code]:p-0",
        className,
      )}
      {...props}
    />
  ),
  table: ({ className, node: _node, ...props }) => (
    <div className="mb-2.5 overflow-x-auto">
      <table className={cn("w-full border-collapse text-[0.8125rem] leading-5", className)} {...props} />
    </div>
  ),
  th: ({ className, node: _node, ...props }) => (
    <th className={cn("border-b border-line-strong px-2 py-1.5 text-left font-semibold", className)} {...props} />
  ),
  td: ({ className, node: _node, ...props }) => (
    <td className={cn("border-b border-line px-2 py-1.5 align-top", className)} {...props} />
  ),
  hr: ({ className, node: _node, ...props }) => <hr className={cn("my-4 border-line-strong", className)} {...props} />,
};

/**
 * The Markdown body of a chat answer (with the citations context). `ChatMarkdown` wraps it in
 * the typography div; `LiveAnswer` renders the finished blocks of a live answer through it so the
 * HTML is identical to whole-content rendering.
 */
export function MarkdownBody({
  content,
  citations,
}: {
  content: string;
  citations: Record<string, ChatCitationOut> | null;
}) {
  const context = useMemo<ChatCitationContextValue>(() => ({ citations }), [citations]);
  return (
    <ChatCitationsContext.Provider value={context}>
      <Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeChatCitations()]} components={components}>
        {content}
      </Markdown>
    </ChatCitationsContext.Provider>
  );
}

/**
 * Render one chat answer as Markdown. `citations` is the message's `citations` map (null while
 * the answer streams: the chips render neutral).
 */
export function ChatMarkdown({
  content,
  citations,
}: {
  content: string;
  citations: Record<string, ChatCitationOut> | null;
}) {
  return (
    <div className="min-w-0 text-[0.9375rem] leading-[22px] text-ink">
      <MarkdownBody content={content} citations={citations} />
    </div>
  );
}
