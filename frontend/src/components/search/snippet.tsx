/**
 * A highlighted snippet: the API returns the matching text as segments `[{text, match}]`
 * (T40 contract — never HTML), and the matched pieces are rendered with `<mark>` in the deck's
 * soft green (slide 07). React escapes the text, so a snippet can never inject markup.
 */

import { Fragment } from "react";

import type { SnippetSegment } from "@/components/search/use-search";

export function Snippet({ segments, className }: { segments: readonly SnippetSegment[]; className?: string }) {
  return (
    <span data-testid="snippet" className={className}>
      {segments.map((segment, index) =>
        segment.match ? (
          <mark key={index} className="rounded-[3px] bg-accent-soft px-0.5 text-accent-ink">
            {segment.text}
          </mark>
        ) : (
          // A bare text node: the accessible name keeps the spaces around the marks.
          <Fragment key={index}>{segment.text}</Fragment>
        ),
      )}
    </span>
  );
}
