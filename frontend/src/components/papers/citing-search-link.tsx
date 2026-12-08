/**
 * The paper page's "Search papers citing this" link (objective 4, T46): goes to
 * `/search?cites=<paperId>` — the library scope, so only in-library papers citing this one show
 * up; the user can widen it to all references with the "Include references" toggle on the
 * search page (and narrow it with the citation-type select).
 */

import { Link } from "@tanstack/react-router";
import { Search } from "lucide-react";

import { LINK } from "@/components/papers/paper-ui";

export function CitingSearchLink({ paperId }: { paperId: string }) {
  return (
    <Link
      to="/search"
      search={{ cites: paperId }}
      className={`${LINK} inline-flex items-center gap-1.5 text-[0.8125rem]`}
    >
      <Search className="size-3.5 text-ink-2" aria-hidden />
      Search papers citing this
    </Link>
  );
}
