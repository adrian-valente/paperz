/**
 * Models per LLM task (`GET /admin/models`, `PUT /admin/models/{task}` — design §12): a table
 * task -> LiteLLM model id with inline edit. If the API returns warnings next to the model map
 * (e.g. an unknown model id), they are shown above the table.
 */

import { useState } from "react";
import { Pencil, Save, TriangleAlert, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ADMIN_ROW, ADMIN_TD, ADMIN_TH } from "@/components/admin/admin-styles";
import { modelWarnings, useModels, useSaveModel, type LlmTask } from "@/components/admin/use-admin";

/** Display order of the tasks (the `LlmTask` enum); unknown keys from the API are appended. */
const TASK_ORDER: LlmTask[] = [
  "classify_type",
  "summarize",
  "summarize_section_notes",
  "classify_citations",
  "extract_artifacts",
  "embed",
];

export function ModelsTable() {
  const models = useModels();
  const save = useSaveModel();
  const [editing, setEditing] = useState<LlmTask | null>(null);
  const [value, setValue] = useState("");

  const entries = Object.entries(models.data?.models ?? {}) as [LlmTask, string][];
  entries.sort(([a], [b]) => {
    const ia = TASK_ORDER.indexOf(a);
    const ib = TASK_ORDER.indexOf(b);
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
  });
  const warnings = modelWarnings(models.data);

  const startEdit = (task: LlmTask, current: string) => {
    setEditing(task);
    setValue(current);
  };

  const onSave = (task: LlmTask) => {
    const model = value.trim();
    if (model === "") return;
    save.mutate(
      { task, body: { model } },
      { onSuccess: () => setEditing(null) },
    );
  };

  return (
    <div className="flex min-w-0 flex-col">
      <p className="px-5 pt-4 pb-3 text-[0.8125rem] leading-[19px] text-ink-2">
        LiteLLM ids (e.g. <span className="font-mono text-xs text-ink">mistral/mistral-large-4</span>); a change applies
        to new calls without a restart.
      </p>
      {warnings.length > 0 && (
        <div role="status" className="mx-5 mb-3 flex gap-2.5 rounded-sm bg-amber-soft px-3.5 py-2.5 text-[0.8125rem] text-amber-ink">
          <TriangleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
          <div className="flex flex-col gap-0.5">
            <p className="font-[560]">Warnings from the API</p>
            <ul className="flex flex-col gap-0.5">
              {warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </div>
        </div>
      )}
      <Table className="min-w-[34rem]">
        <TableHeader>
          <TableRow className="border-line hover:bg-transparent">
            <TableHead className={ADMIN_TH}>Task</TableHead>
            <TableHead className={ADMIN_TH}>Model (LiteLLM id)</TableHead>
            <TableHead className={`${ADMIN_TH} w-40 text-right`}>
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {entries.map(([task, model]) => (
            <TableRow key={task} className={ADMIN_ROW}>
              <TableCell className={`${ADMIN_TD} font-mono text-xs`}>{task}</TableCell>
              <TableCell className={ADMIN_TD}>
                {editing === task ? (
                  <Input
                    aria-label={`Model for ${task}`}
                    value={value}
                    onChange={(e) => setValue(e.target.value)}
                    className="h-8 font-mono text-xs md:text-xs"
                  />
                ) : (
                  <span className="font-mono text-xs">{model}</span>
                )}
              </TableCell>
              <TableCell className={`${ADMIN_TD} text-right`}>
                {editing === task ? (
                  <div className="flex justify-end gap-1">
                    <Button
                      type="button"
                      size="sm"
                      className="h-7"
                      onClick={() => onSave(task)}
                      disabled={save.isPending || value.trim() === ""}
                    >
                      <Save aria-hidden /> Save
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      className="size-7"
                      aria-label={`Cancel editing ${task}`}
                      onClick={() => setEditing(null)}
                    >
                      <X aria-hidden />
                    </Button>
                  </div>
                ) : (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-7 text-ink-2 hover:text-ink"
                    onClick={() => startEdit(task, model)}
                  >
                    <Pencil aria-hidden /> Edit
                  </Button>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {save.isError && (
        <p role="alert" className="border-t border-line px-5 py-3 text-[0.8125rem] text-danger">
          {save.error instanceof Error ? save.error.message : "Save failed."}
        </p>
      )}
    </div>
  );
}
