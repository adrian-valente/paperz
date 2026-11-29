/**
 * The type-directed summary card of the paper page (design §4.4, §6.5(b), §9.1): `tldr`
 * prominent, `contributions` as a list, and the schema fields in the order the API sends them
 * (`SummaryFieldOut` carries the type schema's label/description, so the layout follows the
 * primary type without the frontend hard-coding field definitions). A `null` value renders as
 * "Not reported"; lists and JSON objects (e.g. `evaluation: {metrics, datasets, baselines}`)
 * render as bulleted lists and labelled entries.
 */

import { SparklesIcon } from "lucide-react";

import { paperTypeColor, paperTypeLabel } from "@/components/papers/paper-type-colors";
import { AnalysisOutputBadge } from "@/components/papers/output-staleness";
import { parseSummaryValue, type SummaryValue } from "@/components/papers/summary-fields";
import type {
  AnalysisOutputOut,
  SummaryFieldOut,
  SummaryOut,
} from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

function NotReported() {
  return <span className="text-sm italic text-muted-foreground">Not reported</span>;
}

/** Renders a parsed summary value: text, a bulleted list, or labelled entries (recursively). */
function SummaryValueView({ value }: { value: SummaryValue }) {
  switch (value.kind) {
    case "empty":
      return <NotReported />;
    case "text":
      return <p className="text-sm leading-relaxed whitespace-pre-line">{value.text}</p>;
    case "list":
      return (
        <ul className="list-disc space-y-1 pl-5 text-sm leading-relaxed">
          {value.items.map((item, index) => (
            <li key={index}>
              {item.kind === "text" ? item.text : <SummaryValueView value={item} />}
            </li>
          ))}
        </ul>
      );
    case "record":
      return (
        <dl className="space-y-2 border-l pl-3">
          {value.entries.map((entry) => (
            <div key={entry.key}>
              <dt className="text-xs font-medium text-muted-foreground">{entry.label}</dt>
              <dd>
                <SummaryValueView value={entry.value} />
              </dd>
            </div>
          ))}
        </dl>
      );
  }
}

function FieldValue({ field }: { field: SummaryFieldOut }) {
  return <SummaryValueView value={parseSummaryValue(field)} />;
}

export function SummaryCard({
  summary,
  typeName,
  staleOutput,
}: {
  summary: SummaryOut | null;
  /** Display name of the summary's primary type (from the classification, when present). */
  typeName?: string | null;
  /** The per-output staleness entry of the summary (`analysis_outputs`), when the detail
   * carries it; its `reason` explains which input changed. */
  staleOutput?: AnalysisOutputOut | null;
}) {
  if (summary == null) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Summary</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-muted-foreground">
            No summary yet — the paper has not been analyzed.
          </p>
        </CardContent>
      </Card>
    );
  }

  const label = paperTypeLabel(summary.type_key, typeName);
  const color = paperTypeColor(summary.type_key);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Summary
          <Badge
            variant="outline"
            style={{ borderColor: color, color }}
            title={`Primary type: ${summary.type_key}`}
          >
            <span className="size-2 rounded-full" style={{ backgroundColor: color }} aria-hidden />
            {label}
          </Badge>
          <AnalysisOutputBadge output={staleOutput} stale={summary.stale} />
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {summary.tldr != null && summary.tldr !== "" && (
          <p className="border-l-2 pl-3 text-[15px] font-medium leading-relaxed" data-testid="summary-tldr">
            {summary.tldr}
          </p>
        )}
        {summary.contributions != null && summary.contributions.length > 0 && (
          <div className="flex flex-col gap-1.5">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold">
              <SparklesIcon className="size-4 text-muted-foreground" aria-hidden />
              Contributions
            </h3>
            <ul className="list-disc space-y-1 pl-5 text-sm leading-relaxed">
              {summary.contributions.map((contribution, index) => (
                <li key={index}>{contribution}</li>
              ))}
            </ul>
          </div>
        )}
        <dl className="flex flex-col gap-3">
          {(summary.fields ?? []).map((field) => (
            <div key={field.key} className="flex flex-col gap-1">
              <dt className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                {field.label}
                {field.description != null && field.description !== "" && (
                  <span className="normal-case font-normal"> — {field.description}</span>
                )}
              </dt>
              <dd>
                <FieldValue field={field} />
              </dd>
            </div>
          ))}
        </dl>
        <p className="text-xs text-muted-foreground">
          {summary.model != null && <span>model {summary.model} · </span>}
          prompt v{summary.prompt_version ?? "?"} · summary v{summary.version} · type v
          {summary.type_version}
        </p>
      </CardContent>
    </Card>
  );
}
