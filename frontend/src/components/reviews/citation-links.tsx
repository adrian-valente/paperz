/**
 * The rendered citation group (design §6.8): `[@key]` becomes a link to the paper page with a
 * hover card showing the paper's meta. Keys resolve through `CitationPapersContext` (the label's
 * papers); an unknown key renders as plain text, never a broken link.
 */

import { useContext } from "react";
import { Link } from "@tanstack/react-router";

import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import {
  CitationPapersContext,
  parseCitationGroupTokens,
  type PaperListItem,
} from "@/components/reviews/citations";

function authorNames(paper: PaperListItem): string {
  const names = paper.authors.map((a) => a.name);
  if (names.length <= 3) return names.join(", ");
  return `${names.slice(0, 3).join(", ")} et al.`;
}

/** A known citation key: a link to the paper page with a hover card showing the paper's meta. */
export function CitationPaperLink({ citationKey, paper }: { citationKey: string; paper: PaperListItem }) {
  return (
    <HoverCard openDelay={150} closeDelay={100}>
      <HoverCardTrigger asChild>
        <Link
          to="/papers/$paperId"
          params={{ paperId: paper.id }}
          className="font-medium text-primary underline decoration-dotted underline-offset-2 hover:text-primary/80"
        >
          @{citationKey}
        </Link>
      </HoverCardTrigger>
      <HoverCardContent>
        <div className="flex flex-col gap-1">
          <p className="text-sm font-medium">{paper.title ?? "Untitled"}</p>
          <p className="text-xs text-muted-foreground">
            {authorNames(paper)}
            {paper.year != null && ` (${paper.year})`}
            {paper.venue != null && ` — ${paper.venue}`}
          </p>
          <Link
            to="/papers/$paperId"
            params={{ paperId: paper.id }}
            className="mt-1 text-xs text-primary underline underline-offset-2"
          >
            Open paper
          </Link>
        </div>
      </HoverCardContent>
    </HoverCard>
  );
}

/**
 * One citation group rendered: `[` + one hover-card link per known key (unknown keys stay plain
 * text) + `]`, with the original separators preserved (`[@a, @b]` keeps its comma). When no key
 * resolves, the raw `[@…]` text is rendered untouched.
 */
export function CitationLinks({ raw }: { raw: string }) {
  const papers = useContext(CitationPapersContext);
  const match = /^\[@([^[]+)\]$/.exec(raw);
  const tokens = match ? parseCitationGroupTokens(match[1] ?? "") : [];
  const resolved = tokens.flatMap((token) =>
    token.type === "key" ? [{ key: token.key, paper: papers.get(token.key) }] : [],
  );
  if (tokens.length === 0 || resolved.every((entry) => entry.paper == null)) {
    return <>{raw}</>;
  }
  return (
    <>
      {"["}
      {tokens.map((token, index) =>
        token.type === "sep" ? (
          <span key={index}>{token.text}</span>
        ) : (
          <CitationKeyToken key={index} citationKey={token.key} paper={papers.get(token.key)} />
        ),
      )}
      {"]"}
    </>
  );
}

/** One key inside a group: a hover-card link when known, plain `@key` text when not. */
function CitationKeyToken({
  citationKey,
  paper,
}: {
  citationKey: string;
  paper: PaperListItem | undefined;
}) {
  if (paper == null) return <>{`@${citationKey}`}</>;
  return <CitationPaperLink citationKey={citationKey} paper={paper} />;
}
