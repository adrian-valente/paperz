/**
 * The Summary row's panel (A3, slide 05; design §4.4, §6.5(b), §9.1). The TL;DR sits in the
 * header; here the contributions come first, then the type-directed fields in the order the API
 * sends them (`SummaryFieldOut` carries the type schema's label and description, so the layout
 * follows the primary type without the frontend hard-coding field definitions). Opening the row
 * shows the whole summary: every contribution and every field in full, with no per-field
 * "more" / "less". A `null` value reads "Not reported"; lists and JSON objects (a method paper's
 * `evaluation: {metrics, datasets, baselines}`) render as lists and labelled lines. The footer
 * carries the type, the model, the prompt and summary versions, and Collapse.
 */

import { paperTypeLabel } from "@/components/papers/paper-type-colors";
import { StaleOutputNote } from "@/components/papers/output-staleness";
import { LINK, PANEL_FOOT, QUIET_BUTTON } from "@/components/papers/paper-ui";
import { parseSummaryValue, type SummaryValue } from "@/components/papers/summary-fields";
import type { AnalysisOutputOut, SummaryFieldOut, SummaryOut } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const PROSE = "font-serif text-[1rem] leading-[25px] text-ink";
const URL_ONLY = /^https?:\/\/\S+$/;

function NotReported() {
  return <span className="font-serif text-[0.9375rem] text-ink-2 italic">Not reported</span>;
}

function Prose({ text }: { text: string }) {
  if (URL_ONLY.test(text)) {
    return (
      <a href={text} target="_blank" rel="noreferrer" className={cn(LINK, "font-sans text-[0.875rem] break-all")}>
        {text.replace(/^https?:\/\//, "")}
      </a>
    );
  }
  return <>{text}</>;
}

/** Text items of a list or record entry joined on one line ("a; b; c"), or null when nested. */
function inlineText(value: SummaryValue): string | null {
  if (value.kind === "text") return value.text;
  if (value.kind === "list" && value.items.every((item) => item.kind === "text")) {
    return value.items.map((item) => (item.kind === "text" ? item.text : "")).join("; ");
  }
  return null;
}

/** Renders a parsed summary value: text, a bulleted list, or labelled entries (recursively). */
function SummaryValueView({ value }: { value: SummaryValue }) {
  switch (value.kind) {
    case "empty":
      return <NotReported />;
    case "text":
      return (
        <span className="whitespace-pre-line">
          <Prose text={value.text} />
        </span>
      );
    case "list":
      return (
        <ul className="m-0 list-disc pl-[18px] text-[0.9375rem] leading-[23px] marker:text-ink-3">
          {value.items.map((item, index) => (
            <li key={index} className="my-0.5">
              {item.kind === "text" ? <Prose text={item.text} /> : <SummaryValueView value={item} />}
            </li>
          ))}
        </ul>
      );
    case "record": {
      if (value.entries.every((entry) => inlineText(entry.value) !== null || entry.value.kind === "empty")) {
        return (
          <div className="text-[0.9375rem] leading-[23px]">
            {value.entries.map((entry) => (
              <div key={entry.key}>
                <span className="mr-1.5 font-sans text-xs font-semibold text-ink-2">{entry.label}</span>
                {entry.value.kind === "empty" ? <NotReported /> : inlineText(entry.value)}
              </div>
            ))}
          </div>
        );
      }
      return (
        <dl className="space-y-1.5 border-l border-line pl-3">
          {value.entries.map((entry) => (
            <div key={entry.key}>
              <dt className="font-sans text-xs font-semibold text-ink-2">{entry.label}</dt>
              <dd>
                <SummaryValueView value={entry.value} />
              </dd>
            </div>
          ))}
        </dl>
      );
    }
  }
}

function Field({ field }: { field: SummaryFieldOut }) {
  return (
    <div className="py-[9px]" data-field-key={field.key}>
      <dt className="caps mb-[3px]" title={field.description ?? undefined}>
        {field.label}
      </dt>
      <dd className={cn(PROSE, "m-0")}>
        <SummaryValueView value={parseSummaryValue(field)} />
      </dd>
    </div>
  );
}

function Contributions({ items }: { items: string[] }) {
  return (
    <section className="pt-1 pb-[9px]" aria-label="Contributions">
      <h4 className="caps m-0 mb-[3px]">Contributions</h4>
      <ol className={cn(PROSE, "m-0 list-decimal pl-5 marker:text-ink-2")}>
        {items.map((contribution, index) => (
          <li key={index}>{contribution}</li>
        ))}
      </ol>
    </section>
  );
}

export function SummaryPanel({
  paperId,
  summary,
  typeName,
  staleOutput,
  onCollapse,
}: {
  paperId: string;
  summary: SummaryOut | null;
  /** Display name of the summary's primary type (from the classification, when present). */
  typeName?: string | null;
  /** The `summary` entry of `analysis_outputs`: its reason and a re-run when stale. */
  staleOutput?: AnalysisOutputOut | null;
  /** Collapses the Summary row (the footer's Collapse). */
  onCollapse?: () => void;
}) {
  if (summary == null) {
    return (
      <p className="text-[0.84375rem] text-ink-2">
        No summary yet. The analysis writes it once the paper is parsed; reprocess it from More if it
        is stuck.
      </p>
    );
  }

  const typeLabel = paperTypeLabel(summary.type_key, typeName).split(" / ")[0];
  const contributions = summary.contributions ?? [];

  return (
    <div data-testid="summary-panel">
      <StaleOutputNote paperId={paperId} output={staleOutput ?? (summary.stale ? { name: "summary", exists: true, stale: true } : null)} className="mb-2" />
      {contributions.length > 0 && <Contributions items={contributions} />}
      <dl className="m-0">
        {(summary.fields ?? []).map((field) => (
          <Field key={field.key} field={field} />
        ))}
      </dl>
      <div className={PANEL_FOOT}>
        <span className="min-w-0">
          {typeLabel} paper fields · LLM summary
          {summary.model != null && <> · model {summary.model}</>} · prompt v{summary.prompt_version ?? "?"} ·
          summary v{summary.version} · type v{summary.type_version}
        </span>
        <span className="flex-1" />
        {onCollapse !== undefined && (
          <Button type="button" variant="ghost" className={QUIET_BUTTON} onClick={onCollapse}>
            Collapse
          </Button>
        )}
      </div>
    </div>
  );
}
