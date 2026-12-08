/**
 * The label's papers (A7, slide 09: "Papers fold below"; inventory LB10): the library's reading
 * list rows (`ReadingList` + `PaperRow`, virtualized, keyboard and J/K list context included),
 * oldest first, each meta line saying first how the paper got the label — "LLM · 92%" (the
 * rationale as its tooltip), "from abstract", "added by you" — then its year and authors; the
 * papers the user removed the label from come last, marked "removed by you" (the order is
 * `sortLabelPapers`, `label-papers-model.ts`).
 */

import { Fragment, type ReactNode } from "react";

import type { LabelOut, LabelPaperEntry } from "@/components/labels/use-labels";
import { PaperRow, PaperRowException, PaperTypeCell } from "@/routes/library/paper-row";
import { ReadingList } from "@/routes/library/reading-list";
import { authorsLine } from "@/routes/library/reading-row-model";

function percent(confidence: number | null | undefined): string | null {
  return confidence == null ? null : `${Math.round(confidence * 100)}%`;
}

/** The meta segments that say how the paper carries the label. */
function labellingMeta(entry: LabelPaperEntry): ReactNode[] {
  const segments: ReactNode[] = [];
  const { llm, human } = entry;
  if (human?.rejected === true) {
    segments.push(
      <span key="removed" className="font-[560] text-ink" title={human.rationale ?? undefined}>
        removed by you
      </span>,
    );
  } else if (human !== null) {
    segments.push(
      <span key="human" className="text-ink" title={human.rationale ?? undefined}>
        added by you
      </span>,
    );
  }
  if (llm !== null) {
    const confidence = percent(llm.confidence);
    segments.push(
      <span key="llm" title={llm.rationale ?? undefined}>
        {human?.rejected === true ? "LLM suggested" : "LLM"}
        {confidence !== null && ` · ${confidence}`}
      </span>,
    );
    if (llm.basis === "abstract") {
      segments.push(
        <span key="basis" title="Labelled from title + abstract; redone from the full text once the PDF is parsed">
          from abstract
        </span>,
      );
    }
  }
  return segments;
}

/** The meta line, how the paper carries the label first: "LLM · 92% · from abstract · 2005 · L. Olovsson…". */
function labelPaperMeta(entry: LabelPaperEntry): ReactNode {
  const segments = labellingMeta(entry);
  if (entry.paper.year != null) segments.push(<span key="year">{entry.paper.year}</span>);
  const authors = authorsLine(entry.paper.authors);
  if (authors !== "") segments.push(<span key="authors">{authors}</span>);
  return segments.map((segment, index) => (
    <Fragment key={index}>
      {index > 0 && (
        <span aria-hidden className="px-[5px] text-ink-3">
          ·
        </span>
      )}
      {segment}
    </Fragment>
  ));
}

export function LabelPapersList({
  label,
  entries,
  hasNextPage,
  isFetchingNextPage,
  nextPageError,
  fetchNextPage,
}: {
  label: LabelOut;
  /** Already sorted (`sortLabelPapers`). */
  entries: readonly LabelPaperEntry[];
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  nextPageError: boolean;
  fetchNextPage: () => void;
}) {
  if (entries.length === 0 && !hasNextPage) {
    return (
      <p className="py-3 text-[0.84375rem] text-ink-2">
        No paper carries this label yet. Add it from a paper&apos;s Labels row
        {label.created_by === "llm" ? ", or wait for the next papers to be labelled" : ""}.
      </p>
    );
  }
  const byId = new Map(entries.map((entry) => [entry.paper.id, entry]));
  return (
    <ReadingList
      items={entries.map((entry) => entry.paper)}
      label={`Papers labelled ${label.name}`}
      backLabel={label.name}
      groupByDay={false}
      hasNextPage={hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      nextPageError={nextPageError}
      fetchNextPage={fetchNextPage}
      renderRow={(item, { tabbable }) => {
        const entry = byId.get(item.id);
        return (
          <PaperRow
            item={item}
            tabbable={tabbable}
            hoverActions
            showLabels={false}
            metaOverride={entry === undefined ? undefined : labelPaperMeta(entry)}
            trailing={
              <>
                <PaperRowException item={item} />
                <PaperTypeCell item={item} />
              </>
            }
          />
        );
      }}
    />
  );
}
