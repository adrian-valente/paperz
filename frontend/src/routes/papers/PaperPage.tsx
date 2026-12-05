/**
 * Paper page (`/papers/$paperId`, objective 8 + sprint 2 / T23): metadata with per-field source
 * hints (design §13.1), external ID links (incl. the Semantic Scholar page when `ids.s2_id` is
 * set), the type badge with its human override, the live queue status strip (SSE `queue.item` /
 * `queue.step` / `analysis.substep` / `paper.status`), live analysis progress (SSE
 * `analysis.substep`), the type-directed summary, the sprint-3 labels section (T36), grouped
 * artifacts, per-output stale markers
 * (`analysis_outputs`), the queue status panel, and references / in-library cited-by with
 * citation-type chips, the override popover and context hover cards. `paper.status` and queue
 * SSE events invalidate these queries, so the page updates live while the paper is processed.
 */

import { useMemo, type ReactNode } from "react";
import { Link, useParams } from "@tanstack/react-router";

import { outputByName } from "@/components/papers/analysis";
import { GroupedArtifacts } from "@/components/papers/artifacts-grouped";
import { AnalysisProgress } from "@/components/papers/analysis-progress";
import { PaperAnnotationsSection } from "@/components/papers/annotations-section";
import { PaperStatusBadge, PdfStatusBadge } from "@/components/papers/badges";
import { CitationList } from "@/components/papers/citations";
import { CitingSearchLink } from "@/components/papers/citing-search-link";
import { ExternalIdLinks } from "@/components/papers/external-ids";
import { FieldSourceHint } from "@/components/papers/field-source";
import { PaperLabelsSection } from "@/components/papers/labels-section";
import { PaperNotesSection } from "@/components/papers/notes-section";
import { AnalysisOutputBadge } from "@/components/papers/output-staleness";
import { QueueStatusPanel, QueueStatusStrip } from "@/components/papers/queue-status";
import { ReadButton } from "@/components/papers/read-button";
import { ReprocessMenu } from "@/components/papers/reprocess-menu";
import { SummaryCard } from "@/components/papers/summary";
import { PaperTypeOverride } from "@/components/papers/type-badge";
import { ApiRequestError, usePaper, type SourceName } from "@/components/papers/use-papers";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { OpenGraphLink } from "@/graph/OpenGraphLink";
import { formatDateTime } from "@/lib/format";

function MetaItem({
  label,
  value,
  source,
}: {
  label: string;
  value: ReactNode;
  source?: SourceName | null;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
        {label}
        <FieldSourceHint source={source} />
      </span>
      <span className="truncate text-sm" title={typeof value === "string" ? value : undefined}>
        {value}
      </span>
    </div>
  );
}

export function PaperPage() {
  const { paperId } = useParams({ from: "/papers/$paperId" });
  const query = usePaper(paperId);

  const authors = useMemo(
    () => (query.data?.authors ?? []).map((author) => author.name).join(", "),
    [query.data?.authors],
  );

  if (query.isPending) {
    return (
      <section className="flex flex-col gap-4">
        <h1 className="text-2xl font-semibold">Paper</h1>
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-5 w-1/3" />
        <Skeleton className="h-40 w-full" />
      </section>
    );
  }
  if (query.isError) {
    if (query.error instanceof ApiRequestError && query.error.status === 404) {
      return (
        <section className="flex flex-col gap-3">
          <h1 className="text-2xl font-semibold">Paper</h1>
          <Alert variant="destructive">
            <AlertTitle>Paper not found</AlertTitle>
            <AlertDescription>
              No paper with id <code>{paperId}</code> exists in this library.
            </AlertDescription>
          </Alert>
          <div>
            <Link to="/library" className="underline underline-offset-2">
              Back to the library
            </Link>
          </div>
        </section>
      );
    }
    return (
      <section className="flex flex-col gap-3">
        <h1 className="text-2xl font-semibold">Paper</h1>
        <Alert variant="destructive">
          <AlertDescription>Could not load the paper: {query.error.message}</AlertDescription>
        </Alert>
      </section>
    );
  }

  const paper = query.data;
  const fieldSources = paper.field_sources ?? {};
  const analysisOutputs = paper.analysis_outputs ?? [];

  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-2">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <h1 className="max-w-3xl text-2xl font-semibold">
            {paper.title ?? "(untitled)"}{" "}
            <span className="align-middle">
              <FieldSourceHint source={fieldSources.title} />
            </span>
          </h1>
          <div className="flex flex-wrap items-center gap-2">
            <PaperStatusBadge status={paper.status} />
            <PdfStatusBadge status={paper.pdf_status} />
            <ReprocessMenu paperId={paper.id} />
            <ReadButton paper={paper} />
            <OpenGraphLink paperId={paper.id} />
          </div>
        </div>
        <PaperTypeOverride
          paper={paper}
          staleOutput={outputByName(analysisOutputs, "type")}
        />
        <p className="text-muted-foreground">{authors || "No authors recorded"}</p>
        <div className="flex flex-wrap gap-x-6 gap-y-2">
          <MetaItem label="Year" value={paper.year ?? "—"} source={fieldSources.year} />
          <MetaItem label="Venue" value={paper.venue ?? "—"} source={fieldSources.venue} />
          <MetaItem
            label="Published"
            value={paper.publication_date ?? "—"}
            source={fieldSources.publication_date}
          />
          <MetaItem label="Citation key" value={paper.citation_key ?? "—"} />
          <MetaItem
            label="Origin"
            value={
              paper.is_seed ? (
                <Badge variant="secondary">seed</Badge>
              ) : (
                <span>explored · depth {paper.min_depth}</span>
              )
            }
          />
          {paper.discovered_from != null && (
            <MetaItem
              label="Discovered from"
              value={
                <Link
                  to="/papers/$paperId"
                  params={{ paperId: paper.discovered_from }}
                  className="underline underline-offset-2"
                >
                  the citing paper
                </Link>
              }
            />
          )}
          <MetaItem label="Added" value={formatDateTime(paper.created_at)} />
        </div>
      </header>

      <QueueStatusStrip paperId={paper.id} queue={paper.queue ?? null} />

      <Card>
        <CardHeader>
          <CardTitle>External identifiers</CardTitle>
        </CardHeader>
        <CardContent>
          <ExternalIdLinks ids={paper.ids} />
        </CardContent>
      </Card>

      <AnalysisProgress
        paperId={paper.id}
        status={paper.analysis_status}
        outputs={analysisOutputs}
      />

      <SummaryCard
        summary={paper.summary ?? null}
        typeName={paper.classification?.primary?.name ?? null}
        staleOutput={outputByName(analysisOutputs, "summary")}
      />

      <PaperLabelsSection paper={paper} staleOutput={outputByName(analysisOutputs, "labels")} />

      <PaperNotesSection paperId={paper.id} />

      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center gap-2">
            Artifacts
            <AnalysisOutputBadge output={outputByName(analysisOutputs, "artifacts")} />
          </CardTitle>
        </CardHeader>
        <CardContent>
          <GroupedArtifacts artifacts={paper.artifacts} artifactsByKind={paper.artifacts_by_kind} />
        </CardContent>
      </Card>

      <PaperAnnotationsSection paper={paper} />

      <Card>
        <CardHeader>
          <CardTitle>Abstract</CardTitle>
          <FieldSourceHint source={fieldSources.abstract} />
        </CardHeader>
        <CardContent>
          {paper.abstract != null && paper.abstract !== "" ? (
            <p className="max-w-prose text-sm leading-relaxed whitespace-pre-line">
              {paper.abstract}
            </p>
          ) : (
            <p className="text-sm text-muted-foreground">No abstract recorded yet.</p>
          )}
        </CardContent>
      </Card>

      <QueueStatusPanel queue={paper.queue ?? null} />

      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center gap-2">
            References
            <AnalysisOutputBadge output={outputByName(analysisOutputs, "citation_types")} />
          </CardTitle>
        </CardHeader>
        <CardContent>
          <CitationList paperId={paper.id} direction="out" />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center justify-between gap-2">
            <span>Cited by (in this library)</span>
            <CitingSearchLink paperId={paper.id} />
          </CardTitle>
        </CardHeader>
        <CardContent>
          <CitationList paperId={paper.id} direction="in" />
        </CardContent>
      </Card>

      <Separator />
      <p className="text-xs text-muted-foreground">
        Updated {formatDateTime(paper.updated_at)} · paper data from Semantic Scholar and other
        sources, see the footer.
      </p>
    </section>
  );
}
