/**
 * External identifier links for the paper page (design §4.1): DOI, arXiv, PubMed/PMCID and the
 * Semantic Scholar page (linked when `ids.s2_id` is set, per the S2 license attribution in
 * design §13.1).
 */

import { ExternalLinkIcon } from "lucide-react";

import type { ExternalIds } from "@/components/papers/use-papers";
import { externalIdLinks } from "@/components/papers/meta";

export function ExternalIdLinks({ ids }: { ids: ExternalIds }) {
  const links = externalIdLinks(ids);
  if (links.length === 0)
    return <p className="text-sm text-muted-foreground">No external identifiers.</p>;
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1">
      {links.map((link) => (
        <li key={link.url}>
          <a
            href={link.url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-sm underline underline-offset-2 hover:text-foreground"
          >
            {link.label}
            <ExternalLinkIcon className="size-3.5 text-muted-foreground" aria-hidden />
          </a>
        </li>
      ))}
    </ul>
  );
}
