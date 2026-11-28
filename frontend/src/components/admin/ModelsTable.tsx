/**
 * Models per LLM task (`GET /admin/models`, `PUT /admin/models/{task}` — design §12): a table
 * task -> LiteLLM model id with inline edit. If the API returns warnings next to the model map
 * (e.g. an unknown model id), they are shown above the table.
 */

import { useState } from "react";
import { Pencil, Save, TriangleAlert, X } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
    <div className="flex flex-col gap-3">
      {warnings.length > 0 && (
        <Alert>
          <TriangleAlert aria-hidden />
          <AlertTitle>Warnings from the API</AlertTitle>
          <AlertDescription>
            <ul className="list-disc pl-4">
              {warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </AlertDescription>
        </Alert>
      )}
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Task</TableHead>
            <TableHead>Model (LiteLLM id)</TableHead>
            <TableHead className="w-40">Actions</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {entries.map(([task, model]) => (
            <TableRow key={task}>
              <TableCell className="font-mono text-sm">{task}</TableCell>
              <TableCell>
                {editing === task ? (
                  <Input
                    aria-label={`Model for ${task}`}
                    value={value}
                    onChange={(e) => setValue(e.target.value)}
                    className="font-mono"
                  />
                ) : (
                  <span className="font-mono text-sm">{model}</span>
                )}
              </TableCell>
              <TableCell>
                {editing === task ? (
                  <div className="flex gap-1">
                    <Button
                      type="button"
                      size="xs"
                      onClick={() => onSave(task)}
                      disabled={save.isPending || value.trim() === ""}
                    >
                      <Save aria-hidden /> Save
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      aria-label={`Cancel editing ${task}`}
                      onClick={() => setEditing(null)}
                    >
                      <X aria-hidden />
                    </Button>
                  </div>
                ) : (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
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
        <p role="alert" className="text-sm text-destructive">
          {save.error instanceof Error ? save.error.message : "Save failed."}
        </p>
      )}
    </div>
  );
}
