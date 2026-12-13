/**
 * The Analysis row of the paper page (A3 Record group, design §6.5): the paper type with its
 * confidence, source and basis, the human override (`PaperTypeOverride`: secondary types, "from
 * abstract", "LLM suggests X" while overridden), the rationale, the analysis state, and every
 * analysis output with its staleness (P17): a stale output shows why and re-runs alone; "Re-run
 * analysis" re-runs the analyze step, which skips the outputs that are already current.
 */

import { outputByName, staleOutputs } from "@/components/papers/analysis";
import { AnalysisOutputsList, ReprocessAnalysisButton } from "@/components/papers/output-staleness";
import { formatLongDate } from "@/components/papers/paper-previews";
import { PANEL_FOOT } from "@/components/papers/paper-ui";
import { PaperTypeOverride } from "@/components/papers/type-badge";
import type { AnalysisStatus, PaperDetail } from "@/components/papers/use-papers";

const STATUS_NOTES: Partial<Record<AnalysisStatus, string>> = {
  not_started: "Not analyzed yet. The analysis runs once the paper is parsed; reprocess it to run it now.",
  running: "The analysis is running; the outputs below update as each sub-step lands.",
  failed: "The last analysis run failed. Re-run it below or reprocess the paper.",
  stale: "Some outputs were written with an older prompt, taxonomy or model.",
};

export function AnalysisPanel({ paper }: { paper: PaperDetail }) {
  const classification = paper.classification ?? null;
  const outputs = paper.analysis_outputs ?? [];
  const stale = staleOutputs(outputs).length;
  const analyzedAt = classification?.updated_at ?? paper.summary?.created_at ?? null;
  const note = paper.analysis_status != null ? STATUS_NOTES[paper.analysis_status] : undefined;

  return (
    <div className="flex flex-col gap-2 text-[0.84375rem] leading-5" data-testid="analysis-panel">
      <PaperTypeOverride paper={paper} staleOutput={outputByName(outputs, "type")} />
      {classification !== null && (
        <p className="text-ink-2">
          confidence {Math.round(classification.confidence * 100)}% ·{" "}
          {classification.source === "human" ? "set by you" : "by LLM"}
          {classification.basis === "full_text" && " · from full text"}
          {classification.model != null && <> · model {classification.model}</>}
          {classification.prompt_version != null && <> · prompt v{classification.prompt_version}</>}
        </p>
      )}
      {classification?.rationale != null && classification.rationale !== "" && (
        <p className="font-serif text-[0.90625rem] leading-[22px] text-ink-2" data-testid="type-rationale">
          {classification.rationale}
        </p>
      )}
      {note !== undefined && (
        <p className={paper.analysis_status === "failed" ? "text-danger" : "text-ink-2"} data-analysis-status-note={paper.analysis_status}>
          {note}
        </p>
      )}
      <div className="mt-1">
        <AnalysisOutputsList paperId={paper.id} outputs={outputs} />
      </div>
      <div className={PANEL_FOOT}>
        <span>
          {outputs.length > 0 ? `${outputs.length - stale} of ${outputs.length} outputs current` : "No outputs yet"}
          {analyzedAt !== null && <> · analyzed {formatLongDate(analyzedAt)}</>}
        </span>
        <span className="flex-1" />
        <ReprocessAnalysisButton paperId={paper.id} />
      </div>
    </div>
  );
}
