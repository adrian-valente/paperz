/**
 * The disclosure stack of the paper page (A3, slides 04, 05): everything that is not an essential
 * is one row with a live preview and a count, in three groups —
 *
 *   READING  Summary · Abstract · References · Cited by
 *   YOURS    Notes · Annotations
 *   RECORD   Links & files · Details · Analysis · Processing
 *
 * Rows unfold in place (the primitive's FLIP), their header sticks with Collapse while open, Esc
 * collapses, and the open rows are remembered per paper (`rememberScope`). A panel renders on
 * first open, so the reference lists load only when asked for. Staleness is one amber dot on the
 * row it affects (A4): Summary, References (citation types, reference checks), Links & files
 * (artifacts) and Analysis (any output).
 */

import {
  ActivityIcon,
  AlignLeftIcon,
  ArrowLeftToLineIcon,
  ArrowRightFromLineIcon,
  HighlighterIcon,
  InfoIcon,
  Link2Icon,
  PencilIcon,
  SparklesIcon,
  TextIcon,
} from "lucide-react";

import { staleRowLabel, outputByName } from "@/components/papers/analysis";
import { AnalysisPanel } from "@/components/papers/analysis-panel";
import { AnnotationsPreview, PaperAnnotationsPanel } from "@/components/papers/annotations-section";
import { LinksPanel } from "@/components/papers/artifacts-grouped";
import { CitationsPanel } from "@/components/papers/citations";
import { FieldSourceHint } from "@/components/papers/field-source";
import { PaperNotesSection } from "@/components/papers/notes-section";
import { PaperDetailsPanel } from "@/components/papers/paper-details";
import {
  analysisOutputsMeta,
  analysisPreview,
  citedByPreview,
  detailsPreview,
  emptyAnnotationsPreview,
  linksPreview,
  processingPreview,
  referencesPreview,
  summaryPreview,
} from "@/components/papers/paper-previews";
import { PANEL_FOOT, setDisclosureRowOpen } from "@/components/papers/paper-ui";
import { ProcessingPanel } from "@/components/papers/queue-status";
import { SummaryPanel } from "@/components/papers/summary";
import type { PaperDetail } from "@/components/papers/use-papers";
import { DisclosureGroup, DisclosureRow } from "@/components/primitives/disclosure-row";

function AbstractPanel({ paper }: { paper: PaperDetail }) {
  const abstract = paper.abstract ?? null;
  if (abstract === null || abstract === "") {
    return <p className="text-[0.84375rem] text-ink-2">No abstract recorded yet.</p>;
  }
  const source = paper.field_sources?.abstract ?? null;
  return (
    <div data-testid="abstract-panel">
      <p className="font-serif text-[1rem] leading-[26px] whitespace-pre-line text-ink">{abstract}</p>
      {source !== null && (
        <div className={PANEL_FOOT}>
          <span>Source</span>
          <FieldSourceHint source={source} />
        </div>
      )}
    </div>
  );
}

export function PaperStack({
  paper,
  substep,
  noteRequest,
}: {
  paper: PaperDetail;
  substep: string | null;
  /** Incremented by the header's Note button. */
  noteRequest: number;
}) {
  const scope = `paper:${paper.id}`;
  const outputs = paper.analysis_outputs;
  const summary = summaryPreview(paper.summary);
  const referenceTotal = paper.reference_counts?.total ?? 0;
  const citedBy = paper.cited_by_count ?? 0;
  const annotationCount = paper.annotation_count ?? 0;
  const notePreview = paper.note_preview ?? null;
  const analysisMeta = analysisOutputsMeta(outputs);
  const analysisStale = staleRowLabel(outputs, ["type", "summary", "labels", "reference_checks", "citation_types", "artifacts", "embeddings"]);

  return (
    <div className="mt-7 flex flex-col" data-testid="paper-stack" data-analysis-status={paper.analysis_status}>
      <DisclosureGroup label="Reading">
        <DisclosureRow
          id="summary"
          rememberScope={scope}
          icon={<AlignLeftIcon />}
          title="Summary"
          preview={summary.preview ?? (paper.analysis_status === "running" ? "Being written…" : "Not summarized yet")}
          serifPreview={summary.preview !== null}
          count={
            summary.meta === null ? undefined : (
              <span className="hidden @min-[600px]/paper:inline">{summary.meta}</span>
            )
          }
          stale={staleRowLabel(outputs, ["summary"])}
        >
          <SummaryPanel
            paperId={paper.id}
            summary={paper.summary ?? null}
            typeName={paper.classification?.primary?.name ?? null}
            staleOutput={outputByName(outputs, "summary")}
            onCollapse={() => setDisclosureRowOpen("summary", false, { focusHeader: true })}
          />
        </DisclosureRow>
        <DisclosureRow
          id="abstract"
          rememberScope={scope}
          icon={<TextIcon />}
          title="Abstract"
          preview={paper.abstract != null && paper.abstract !== "" ? paper.abstract : "No abstract recorded yet"}
          serifPreview={paper.abstract != null && paper.abstract !== ""}
        >
          <AbstractPanel paper={paper} />
        </DisclosureRow>
        <DisclosureRow
          id="references"
          rememberScope={scope}
          icon={<ArrowRightFromLineIcon />}
          title="References"
          preview={referencesPreview(paper.reference_counts)}
          count={referenceTotal}
          stale={staleRowLabel(outputs, ["citation_types", "reference_checks"])}
          panelVariant="wide"
        >
          <CitationsPanel paper={paper} direction="out" />
        </DisclosureRow>
        <DisclosureRow
          id="cited-by"
          rememberScope={scope}
          icon={<ArrowLeftToLineIcon />}
          title="Cited by"
          preview={citedByPreview(citedBy)}
          count={citedBy}
          panelVariant="wide"
        >
          <CitationsPanel paper={paper} direction="in" />
        </DisclosureRow>
      </DisclosureGroup>

      <DisclosureGroup label="Yours">
        <DisclosureRow
          id="notes"
          rememberScope={scope}
          icon={<PencilIcon />}
          title="Notes"
          preview={notePreview !== null && notePreview !== "" ? `“${notePreview}”` : "Add a private note in Markdown"}
        >
          <PaperNotesSection paperId={paper.id} editRequest={noteRequest} />
        </DisclosureRow>
        <DisclosureRow
          id="annotations"
          rememberScope={scope}
          icon={<HighlighterIcon />}
          title="Annotations"
          preview={
            annotationCount > 0 ? (
              <AnnotationsPreview paperId={paper.id} count={annotationCount} />
            ) : (
              emptyAnnotationsPreview(paper)
            )
          }
          count={annotationCount > 0 ? annotationCount : undefined}
        >
          <PaperAnnotationsPanel paper={paper} />
        </DisclosureRow>
      </DisclosureGroup>

      <DisclosureGroup label="Record">
        <DisclosureRow
          id="links"
          rememberScope={scope}
          icon={<Link2Icon />}
          title="Links & files"
          preview={linksPreview(paper)}
          stale={staleRowLabel(outputs, ["artifacts"])}
        >
          <LinksPanel paper={paper} />
        </DisclosureRow>
        <DisclosureRow
          id="details"
          rememberScope={scope}
          icon={<InfoIcon />}
          title="Details"
          preview={
            <>
              {paper.citation_key != null && paper.citation_key !== "" && (
                <>
                  <span className="font-mono text-[0.78125rem]">{paper.citation_key}</span>
                  {" · "}
                </>
              )}
              {detailsPreview(paper)}
            </>
          }
        >
          <PaperDetailsPanel paper={paper} />
        </DisclosureRow>
        <DisclosureRow
          id="analysis"
          rememberScope={scope}
          icon={<SparklesIcon />}
          title="Analysis"
          preview={analysisPreview(paper)}
          count={
            analysisMeta === null ? undefined : (
              <span className={analysisMeta.stale ? "text-amber-ink" : undefined}>{analysisMeta.text}</span>
            )
          }
          stale={analysisStale}
        >
          <AnalysisPanel paper={paper} />
        </DisclosureRow>
        <DisclosureRow
          id="processing"
          rememberScope={scope}
          icon={<ActivityIcon />}
          title="Processing"
          preview={processingPreview(paper, substep)}
        >
          <ProcessingPanel paper={paper} substep={substep} />
        </DisclosureRow>
      </DisclosureGroup>
    </div>
  );
}
