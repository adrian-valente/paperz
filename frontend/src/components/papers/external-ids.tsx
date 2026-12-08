/**
 * External identifier links (design §4.1): DOI, arXiv, PubMed/PMCID and the Semantic Scholar page
 * (linked when `ids.s2_id` is set, per the S2 license attribution in design §13.1). Used by the
 * Links & files and Details rows of the paper page; the More menu lists the same pages.
 */

import { ExternalLinkIcon } from "lucide-react";

import type { ExternalIds } from "@/components/papers/use-papers";
import { externalIdLinks } from "@/components/papers/meta";
import { LINK } from "@/components/papers/paper-ui";

export function ExternalIdLinks({ ids }: { ids: ExternalIds }) {
  const links = externalIdLinks(ids);
  if (links.length === 0) return <p className="text-[0.84375rem] text-ink-2">No external identifiers.</p>;
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1">
      {links.map((link) => (
        <li key={link.url}>
          <a href={link.url} target="_blank" rel="noreferrer" className={`${LINK} inline-flex items-center gap-1 text-[0.84375rem]`}>
            {link.label}
            <ExternalLinkIcon className="size-3" aria-hidden />
          </a>
        </li>
      ))}
    </ul>
  );
}
