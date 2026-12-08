/**
 * `[@citation_key]` citations in review pages (design §6.8; T31 prompts make the LLM cite with
 * these keys). This module is the pure parsing core plus the rehype plugin that turns citations
 * into link anchors while the Markdown is still a tree:
 *
 * - `splitCitationKeys` / `parseCitationGroup` parse `[@key]` and grouped `[@a; @b]` / `[@a, @b]`
 *   (unit-tested directly).
 * - `rehypeCitationKeys` rewrites citation text nodes into `<a class="citation-ref">[@…]</a>`
 *   elements, so citations work inside headings, list items and table cells too (code spans are
 *   left alone). `review-markdown.tsx` maps the `citation-ref` class back to the `CitationLinks`
 *   component (in `citation-links.tsx`), which resolves keys through the label's papers and
 *   renders them author–year ("Devlin et al., 2019"); unknown keys render as plain text, never a
 *   broken link.
 * - `rehypeHeadingIds` gives every heading a stable, unique `id` (the article's table of
 *   contents and deep links).
 */

import { createContext } from "react";

import type { components } from "@/api/schema";
import type { Options } from "react-markdown";

export type PaperListItem = components["schemas"]["PaperListItem"];

/** Matches one citation group: `[@key]`, `[@a; @b]`, `[@a, @b]`. The inner part may not contain brackets. */
const CITATION_RE = /\[(@[^[]+)\]/g;

export interface CitationTextSegment {
  type: "text";
  text: string;
}

export interface CitationGroupSegment {
  type: "citation";
  /** The raw matched text, e.g. `[@a; @b]` — rendered verbatim when no key resolves. */
  raw: string;
  keys: string[];
}

export type CitationSegment = CitationTextSegment | CitationGroupSegment;

/** One token inside `[@…]`: a citation key or the original separator text (kept verbatim). */
export type CitationToken =
  | { type: "key"; key: string }
  | { type: "sep"; text: string };

/**
 * Parse the inside of `[@…]` into key/separator tokens, preserving the original separators
 * (so `[@a, @b]` renders with its comma, not a normalized `"; "`).
 */
export function parseCitationGroupTokens(inner: string): CitationToken[] {
  const tokens: CitationToken[] = [];
  for (const piece of inner.match(/\s*[;,]\s*|[^;,]+/g) ?? []) {
    if (/^\s*[;,]\s*$/.test(piece)) {
      tokens.push({ type: "sep", text: piece });
    } else {
      const key = piece.trim().replace(/^@+/, "");
      if (key !== "") tokens.push({ type: "key", key });
    }
  }
  return tokens;
}

/** Parse the inside of `[@…]`: keys separated by `;` or `,`, each with a leading `@`. */
export function parseCitationGroup(inner: string): string[] {
  return parseCitationGroupTokens(inner)
    .filter((token): token is { type: "key"; key: string } => token.type === "key")
    .map((token) => token.key);
}

/** Split a text node into plain-text and citation-group segments. */
export function splitCitationKeys(text: string): CitationSegment[] {
  const segments: CitationSegment[] = [];
  let last = 0;
  for (const match of text.matchAll(CITATION_RE)) {
    const index = match.index ?? 0;
    if (index > last) segments.push({ type: "text", text: text.slice(last, index) });
    const raw = match[0];
    segments.push({ type: "citation", raw, keys: parseCitationGroup(match[1] ?? "") });
    last = index + raw.length;
  }
  if (last < text.length) segments.push({ type: "text", text: text.slice(last) });
  return segments;
}

/** Extract the citation keys from a raw `[@…]` string (empty when it is not a citation). */
export function citationKeysOf(raw: string): string[] {
  const match = /^\[@([^[]+)\]$/.exec(raw);
  return match ? parseCitationGroup(match[1] ?? "") : [];
}

// --------------------------------------------------------------------------- rehype plugin

/** Minimal structural view of the hast nodes the plugin touches (`@types/hast` is not a direct dep). */
interface HastNode {
  type: string;
  value?: string;
  tagName?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

/** Elements whose text must never become a citation link. */
const SKIP_TAGS = new Set(["pre", "code", "script", "style", "textarea"]);

/** The class that marks a rewritten citation anchor; `review-markdown.tsx` intercepts it. */
export const CITATION_REF_CLASS = "citation-ref";

function citationAnchorNode(raw: string): HastNode {
  return {
    type: "element",
    tagName: "a",
    properties: { className: [CITATION_REF_CLASS] },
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
      const segments = splitCitationKeys(child.value);
      if (!segments.some((s) => s.type === "citation")) continue;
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

type RehypePlugin = NonNullable<Options["rehypePlugins"]>[number];

/** rehype plugin: rewrite `[@…]` text nodes into `<a class="citation-ref">` elements. */
export function rehypeCitationKeys(): RehypePlugin {
  // A unified plugin is an attacher: it is called with its options and returns the transformer
  // that receives the hast tree.
  const attacher = () => {
    return (tree: HastNode) => {
      walk(tree, true);
    };
  };
  return attacher as unknown as RehypePlugin;
}

const HEADING_TAGS = new Set(["h1", "h2", "h3", "h4"]);

/** The plain text of a hast node (headings, for their ids). */
function hastText(node: HastNode): string {
  if (node.type === "text") return node.value ?? "";
  return (node.children ?? []).map(hastText).join("");
}

/** "What the label covers" → "what-the-label-covers"; citation markup and accents dropped. */
export function headingSlug(text: string): string {
  const slug = text
    .replace(/\[@[^\]]*\]/g, "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
  return slug === "" ? "section" : slug;
}

/**
 * rehype plugin: a unique `id` on every heading (`review-<slug>`, then `-2`, `-3` for repeats),
 * stable across renders of the same text, so the table of contents and the scroll anchor of a
 * live swap can find a heading again.
 */
export function rehypeHeadingIds(): RehypePlugin {
  const attacher = () => {
    return (tree: HastNode) => {
      const seen = new Map<string, number>();
      const visit = (node: HastNode): void => {
        if (node.type === "element" && node.tagName != null && HEADING_TAGS.has(node.tagName)) {
          const base = `review-${headingSlug(hastText(node))}`;
          const count = (seen.get(base) ?? 0) + 1;
          seen.set(base, count);
          node.properties = { ...(node.properties ?? {}), id: count === 1 ? base : `${base}-${count}` };
          return;
        }
        for (const child of node.children ?? []) visit(child);
      };
      visit(tree);
    };
  };
  return attacher as unknown as RehypePlugin;
}

/** Every distinct citation key of a Markdown text, in order of first appearance. */
export function citationKeysIn(markdown: string): string[] {
  const keys = new Set<string>();
  for (const segment of splitCitationKeys(markdown)) {
    if (segment.type === "citation") for (const key of segment.keys) keys.add(key);
  }
  return [...keys];
}

// --------------------------------------------------------------------------- lookup

/**
 * What a rendered citation resolves against, provided by `ReviewMarkdown`: citation key -> paper
 * (the label's papers, plus papers found for keys outside the label) and key -> its author–year
 * label ("Devlin et al., 2019a", see `author-year.ts`).
 */
export interface CitationLookup {
  papers: ReadonlyMap<string, PaperListItem>;
  labels: ReadonlyMap<string, string>;
}

export const CitationPapersContext = createContext<CitationLookup>({ papers: new Map(), labels: new Map() });

/** Build the lookup map from a list of papers (e.g. every loaded page of the label detail). */
export function papersByCitationKey(papers: readonly PaperListItem[]): Map<string, PaperListItem> {
  const map = new Map<string, PaperListItem>();
  for (const paper of papers) {
    if (paper.citation_key != null && paper.citation_key !== "" && !map.has(paper.citation_key)) {
      map.set(paper.citation_key, paper);
    }
  }
  return map;
}

/** Flatten a React node to its text content (used to recover the raw `[@…]` from the anchor). */
export function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (typeof node === "object" && "props" in node) {
    return textOf((node as { props?: { children?: unknown } }).props?.children);
  }
  return "";
}
