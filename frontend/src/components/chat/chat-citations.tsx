/**
 * Chat citations (sprint 7): the `[@…]` citations of a chat answer. The parser extends the
 * review-page pattern (`components/reviews/citations.ts`) with the page part: an item is
 * `[@key, p. 4]` or `[@key, pp. 4–6]`, and a group `[@a, p. 3; @b]` splits on `;` only (the `,`
 * belongs to the page part). The `citations` map of the message (the `citations` frame) is
 * keyed by the item exactly as written, without the brackets: `"@devlin2019bert, p. 4"`.
 *
 * `CitationChip` renders one item in its state: `verified` links to the reader at the page,
 * `page_unverified` links to the paper with a quiet mark, `unknown` is plain text with an
 * unverified mark (never a link), and while the answer streams (before the `citations` frame)
 * the chips are neutral.
 */

import { Fragment } from "react";
import { Link } from "@tanstack/react-router";

import type { ChatCitationOut } from "@/components/chat/chat-api";
import { cn } from "@/lib/utils";

/**
 * Matches one candidate citation group: `[@key]`, `[@key, p. 4]`, `[@a, p. 3; @b]`, and a
 * short prefix before the `@` (`[see @k, p. 4]`). No brackets inside; the `@` may sit after a
 * prefix. Whether the bracket is really a citation is decided per item (`isCitationItem`), and
 * a bracket immediately followed by `(` is a Markdown link, not a citation.
 */
const CITATION_RE = new RegExp("\\[([^\\[\\]]*@[^\\[\\]]+)\\]", "g");

/** The full inside of a match (the regex captures it, `@` included). */
function innerOf(match: RegExpMatchArray): string {
  return match[1] ?? "";
}

export interface CitationTextSegment {
  type: "text";
  text: string;
}

export interface CitationGroupSegment {
  type: "citation";
  /** The raw matched text, e.g. `[@a, p. 3; @b]`. */
  raw: string;
  /** The items as written, without the brackets, trimmed: `["@a, p. 3", "@b"]`. */
  items: string[];
}

export type CitationSegment = CitationTextSegment | CitationGroupSegment;

/**
 * Split the inside of `[@…]` into items on `;` (the `,` separates the page part of an item).
 * Each item is kept exactly as written, only trimmed — the backend keys the map with the item
 * as written.
 */
export function chatCitationItems(inner: string): string[] {
  return inner
    .split(";")
    .map((item) => item.trim())
    .filter((item) => item !== "");
}

/**
 * The backend's per-item rule (C2's citations.py): an item is a citation iff it contains an
 * `@key` at the item's start or right after whitespace — so `cf. @c, p. 2` and `e.g. @d` are
 * citations, while `user@host` (no whitespace before the `@`) and `A @ B` (nothing after the
 * `@`) are not.
 */
const CITATION_ITEM_RE = /(?:^|\s)@[^\s,;]+/;

export function isCitationItem(item: string): boolean {
  return CITATION_ITEM_RE.test(item);
}

/** Whitespace-normalized form of an item, for the fallback lookup (item 5). */
function normalizeItem(item: string): string {
  return item.replace(/\s+/g, " ").trim();
}

/**
 * Look an item up in the message's `citations` map: the exact trimmed item first (the backend
 * keys as written), then a whitespace-normalized comparison on both sides (a soft line break
 * inside the group must not break the lookup).
 */
export function lookupCitation(
  citations: Record<string, ChatCitationOut>,
  item: string,
): ChatCitationOut | undefined {
  const exact = citations[item];
  if (exact !== undefined) return exact;
  const normalized = normalizeItem(item);
  for (const key of Object.keys(citations)) {
    if (normalizeItem(key) === normalized) return citations[key];
  }
  return undefined;
}

/** Split a text node into plain-text and citation-group segments. */
export function splitChatCitations(text: string): CitationSegment[] {
  const segments: CitationSegment[] = [];
  let last = 0;
  for (const match of text.matchAll(CITATION_RE)) {
    const index = match.index ?? 0;
    const raw = match[0];
    const items = chatCitationItems(innerOf(match));
    // A bracket immediately followed by `(` is a Markdown link, and one with no citation item
    // is plain text: both stay in the surrounding text (last is not advanced).
    const isLink = text.charAt(index + raw.length) === "(";
    if (isLink || !items.some(isCitationItem)) continue;
    if (index > last) segments.push({ type: "text", text: text.slice(last, index) });
    segments.push({ type: "citation", raw, items });
    last = index + raw.length;
  }
  if (last < text.length) segments.push({ type: "text", text: text.slice(last) });
  return segments;
}

/** The items of a raw `[@…]` group (empty when it is not a citation). */
export function citationItemsOf(raw: string): string[] {
  const match = new RegExp("^\\[([^\\[\\]]*@[^\\[\\]]+)\\]$").exec(raw);
  return match === null ? [] : chatCitationItems(match[1] ?? "");
}

/** Every citation item of a Markdown answer, in order of first appearance. */
export function chatCitationItemsIn(markdown: string): string[] {
  const items = new Set<string>();
  for (const segment of splitChatCitations(markdown)) {
    if (segment.type === "citation") for (const item of segment.items) items.add(item);
  }
  return [...items];
}

/** The page a `verified` citation links to (its `page_from`; `page_to` only widens the range). */
export function citationLinkPage(citation: ChatCitationOut): number | null {
  return citation.page_from != null && citation.page_from >= 1 ? citation.page_from : null;
}

const CHIP =
  "mx-px inline-flex max-w-full items-baseline gap-1 rounded-[4px] px-1 py-px align-baseline font-mono text-[0.78em] leading-[1.35] outline-none focus-visible:ring-2 focus-visible:ring-ring/60";

/** One citation item as a chip in its state. `citations` null means the answer is streaming. */
export function CitationChip({
  item,
  citation,
  streaming,
}: {
  /** The item as written: `@devlin2019bert, p. 4`. */
  item: string;
  citation: ChatCitationOut | undefined;
  /** True before the `citations` frame: neutral chip, no link. */
  streaming: boolean;
}) {
  const label = item;
  if (streaming) {
    // The citations frame has not arrived yet: a neutral chip, no link.
    return (
      <span className={cn(CHIP, "bg-surface-2 text-ink-2")} data-citation-item={item}>
        {label}
      </span>
    );
  }
  // The map is known: an item missing from it is not verified — render it as unknown.
  const record: ChatCitationOut =
    citation ?? {
      citation_key: item.replace(/^@/, ""),
      paper_id: null,
      page_from: null,
      page_to: null,
      status: "unknown",
    };
  if (record.status === "verified" && record.paper_id !== null && record.paper_id !== undefined) {
    const page = citationLinkPage(record);
    if (page !== null) {
      return (
        <Link
          to="/papers/$paperId/read"
          params={{ paperId: record.paper_id }}
          search={{ page }}
          className={cn(CHIP, "bg-accent-soft text-accent-ink hover:bg-accent-soft/70")}
          data-citation-item={item}
          data-citation-status="verified"
          title={`Open the reader at page ${page}`}
        >
          {label}
        </Link>
      );
    }
    return (
      <Link
        to="/papers/$paperId"
        params={{ paperId: record.paper_id }}
        className={cn(CHIP, "bg-accent-soft text-accent-ink hover:bg-accent-soft/70")}
        data-citation-item={item}
        data-citation-status="verified"
      >
        {label}
      </Link>
    );
  }
  if (record.status === "page_unverified" && record.paper_id !== null && record.paper_id !== undefined) {
    return (
      <Link
        to="/papers/$paperId"
        params={{ paperId: record.paper_id }}
        className={cn(CHIP, "bg-surface-2 text-ink underline decoration-dotted underline-offset-2")}
        data-citation-item={item}
        data-citation-status="page_unverified"
        title="Page not verified: no tool returned this page"
      >
        {label}
        <span aria-hidden className="text-amber-ink">
          !
        </span>
        <span className="sr-only">(page not verified)</span>
      </Link>
    );
  }
  return (
    <span
      className={cn(CHIP, "text-ink-2 line-through decoration-dotted decoration-2")}
      data-citation-item={item}
      data-citation-status="unknown"
      title="Unverified citation: not a paper in your library"
    >
      {label}
    </span>
  );
}

/** One citation group `[@a, p. 3; @b]`: its chips, in order. */
export function CitationGroup({
  raw,
  citations,
}: {
  raw: string;
  /** The message's `citations` map; null while the answer streams (neutral chips). */
  citations: Record<string, ChatCitationOut> | null;
}) {
  const items = citationItemsOf(raw);
  const citationItems = items.filter(isCitationItem);
  if (citationItems.length === 0) return <>{raw}</>;
  return (
    <span>
      {items.map((item, index) => (
        <Fragment key={`${item}-${index}`}>
          {index > 0 && "; "}
          {isCitationItem(item) ? (
            <CitationChip
              item={item}
              citation={citations === null ? undefined : lookupCitation(citations, item)}
              streaming={citations === null}
            />
          ) : (
            <span>{item}</span>
          )}
        </Fragment>
      ))}
    </span>
  );
}
