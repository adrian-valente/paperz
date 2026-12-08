/**
 * The Details row of the paper page (A3 Record group): the bookkeeping that used to sit in the
 * header — citation key (with Copy), year and publication date, venue, identifiers, origin (seed,
 * or explored at depth N from the citing paper), the paper and PDF status, added and updated
 * times — each with the source that supplied it (design §13.1: `field_sources`), and the sources
 * of the fields shown elsewhere (title, authors, abstract).
 */

import { useEffect, useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";

import { ExternalIdLinks } from "@/components/papers/external-ids";
import { FieldSourceHint } from "@/components/papers/field-source";
import { sourceLabel } from "@/components/papers/meta";
import { formatLongDate, paperStatusWord } from "@/components/papers/paper-previews";
import { KV_ROW, LINK } from "@/components/papers/paper-ui";
import type { PaperDetail, PdfStatus, SourceName } from "@/components/papers/use-papers";
import { cn } from "@/lib/utils";

const PDF_WORDS: Record<PdfStatus, string> = {
  unknown: "PDF not searched yet",
  searching: "searching for a PDF",
  found: "PDF found",
  not_found: "no PDF found",
  uploaded: "PDF uploaded",
};

/** Fields whose value is shown elsewhere on the page; their sources are listed together. */
const ELSEWHERE_FIELDS: readonly { key: string; label: string }[] = [
  { key: "title", label: "Title" },
  { key: "authors", label: "Authors" },
  { key: "abstract", label: "Abstract" },
];

function Kv({ label, source, children }: { label: string; source?: SourceName | null; children: ReactNode }) {
  return (
    <div className={KV_ROW}>
      <dt className="text-ink-2">{label}</dt>
      <dd className="m-0 min-w-0 break-words">{children}</dd>
      <span>
        <FieldSourceHint source={source} />
      </span>
    </div>
  );
}

function CopyKey({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <button
      type="button"
      className={cn(LINK, "ml-2 text-[0.78125rem]")}
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => setCopied(true), () => undefined);
      }}
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

export function PaperDetailsPanel({ paper }: { paper: PaperDetail }) {
  const sources = (paper.field_sources ?? {}) as Record<string, SourceName | null | undefined>;
  const elsewhere = ELSEWHERE_FIELDS.map(({ key, label }) => {
    const source = sourceLabel(sources[key]);
    return source === null ? null : `${label}: ${source}`;
  }).filter((entry): entry is string => entry !== null);
  const date = paper.publication_date ?? null;

  return (
    <dl className="m-0 text-[0.84375rem] leading-5" data-testid="details-panel">
      <Kv label="Citation key">
        {paper.citation_key != null && paper.citation_key !== "" ? (
          <>
            <code className="font-mono text-[0.78125rem]">{paper.citation_key}</code>
            <CopyKey value={paper.citation_key} />
          </>
        ) : (
          <span className="text-ink-2">None yet</span>
        )}
      </Kv>
      <Kv label="Year · date" source={sources.year ?? sources.publication_date}>
        {paper.year ?? "—"}
        {date !== null && (
          <span className="text-ink-2">
            {" "}
            · {date}
            {sources.publication_date != null && sources.publication_date !== sources.year && (
              <> ({sourceLabel(sources.publication_date)})</>
            )}
          </span>
        )}
      </Kv>
      <Kv label="Venue" source={sources.venue}>
        {paper.venue != null && paper.venue !== "" ? paper.venue : <span className="text-ink-2">Not reported</span>}
      </Kv>
      <Kv label="Identifiers">
        <ExternalIdLinks ids={paper.ids} />
      </Kv>
      <Kv label="Origin">
        {paper.is_seed ? (
          "Seed (added by hand)"
        ) : (
          <>
            Explored · depth {paper.min_depth}
            {paper.discovered_from != null && (
              <>
                {" · "}
                <Link to="/papers/$paperId" params={{ paperId: paper.discovered_from }} className={LINK}>
                  discovered from the citing paper
                </Link>
              </>
            )}
          </>
        )}
      </Kv>
      <Kv label="Status">
        {paperStatusWord(paper.status)} · {PDF_WORDS[paper.pdf_status] ?? paper.pdf_status}
      </Kv>
      <Kv label="Added · updated">
        {formatLongDate(paper.created_at)} <span className="text-ink-2">· updated {formatLongDate(paper.updated_at)}</span>
      </Kv>
      {elsewhere.length > 0 && (
        <Kv label="Field sources">
          <span className="text-ink-2">{elsewhere.join(" · ")}</span>
        </Kv>
      )}
    </dl>
  );
}
