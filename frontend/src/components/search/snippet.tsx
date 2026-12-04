/**
 * A highlighted snippet: the API returns the matching text as segments `[{text, match}]`
 * (T40 contract — never HTML), and the matched pieces are rendered with `<mark>`. React escapes
 * the text, so a snippet can never inject markup.
 */

import type { SnippetSegment } from "@/components/search/use-search";

export function Snippet({ segments }: { segments: readonly SnippetSegment[] }) {
  return (
    <span data-testid="snippet">
      {segments.map((segment, index) =>
        segment.match ? (
          <mark key={index}>{segment.text}</mark>
        ) : (
          <span key={index}>{segment.text}</span>
        ),
      )}
    </span>
  );
}
