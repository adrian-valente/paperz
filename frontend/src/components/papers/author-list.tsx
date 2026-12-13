/**
 * The authors line of the paper pages (slides 04, 13 and the reference page): three authors,
 * then "+N" which unfolds the full list inline (and "Show less"); "No authors recorded" when empty.
 */

import { useState } from "react";

import { LINK } from "@/components/papers/paper-ui";
import type { PaperDetail } from "@/components/papers/use-papers";
import { cn } from "@/lib/utils";

/** How many authors show before "+N". */
export const SHOWN_AUTHORS = 3;

export function AuthorList({ authors }: { authors: PaperDetail["authors"] }) {
  const [expanded, setExpanded] = useState(false);
  if (authors.length === 0) {
    return <p className="mt-2.5 text-[0.90625rem] leading-[21px] text-ink-2">No authors recorded</p>;
  }
  const hidden = authors.length - SHOWN_AUTHORS;
  const shown = expanded || hidden <= 0 ? authors : authors.slice(0, SHOWN_AUTHORS);
  return (
    <p className="mt-2.5 text-[0.90625rem] leading-[21px] text-ink-2" data-testid="paper-authors">
      {shown.map((author) => author.name).join(", ")}
      {hidden > 0 && (
        <>
          {" "}
          <button
            type="button"
            className={cn(LINK, "font-[560]")}
            aria-expanded={expanded}
            aria-label={expanded ? "Show fewer authors" : `Show all ${authors.length} authors`}
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded ? "Show less" : `+${hidden}`}
          </button>
        </>
      )}
    </p>
  );
}
