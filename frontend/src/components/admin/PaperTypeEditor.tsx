/**
 * Paper-type editor (admin taxonomy, design §4.4/§6.5). Edits the description, the summary
 * schema as an ordered list of fields (name, description, type), the summary instructions and
 * the secondary fields (multi-select of the schema's fields). Saving sends
 * `PUT /admin/taxonomy/paper-types/{key}`, which creates `version + 1` (active) and marks
 * dependent outputs stale; the version history with a diff sits below the form.
 */

import { useState } from "react";
import { ArrowDown, ArrowUp, Plus, Save, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { EditorCard, EditorField, EditorGroup, SaveBar, Tag } from "@/components/admin/editor-ui";
import { TextArea } from "@/components/admin/fields";
import {
  SUMMARY_FIELD_TYPES,
  fieldProblems,
  fieldsToSchema,
  schemaToFields,
  type SummaryFieldDef,
  type SummaryFieldType,
} from "@/components/admin/summary-schema";
import { VersionHistory, type VersionEntry } from "@/components/admin/VersionHistory";
import { paperTypeVersionText } from "@/components/admin/version-text";
import {
  useActivatePaperType,
  useSavePaperType,
  useTaxonomyVersions,
  type PaperTypeOut,
  type PaperTypeUpdate,
} from "@/components/admin/use-admin";

export function PaperTypeEditor({ paperType }: { paperType: PaperTypeOut }) {
  const save = useSavePaperType(paperType.key);
  const activate = useActivatePaperType(paperType.key);
  const versions = useTaxonomyVersions("paper-types", paperType);

  const [name, setName] = useState(paperType.name);
  const [description, setDescription] = useState(paperType.description ?? "");
  const [instructions, setInstructions] = useState(paperType.summary_instructions ?? "");
  const [fields, setFields] = useState<SummaryFieldDef[]>(() => schemaToFields(paperType.summary_schema));
  const [secondary, setSecondary] = useState<string[]>(paperType.secondary_fields ?? []);
  /** Per-field problems of the last save attempt (shown under the field). */
  const [problems, setProblems] = useState<Map<number, string>>(() => new Map());
  const [savedVersion, setSavedVersion] = useState<number | null>(null);

  // The selected version can change under us (e.g. right after a save refetches the list):
  // re-sync the form during render, the React-recommended pattern for prop-derived state.
  const [syncedVersion, setSyncedVersion] = useState(paperType.version);
  if (syncedVersion !== paperType.version) {
    setSyncedVersion(paperType.version);
    setName(paperType.name);
    setDescription(paperType.description ?? "");
    setInstructions(paperType.summary_instructions ?? "");
    setFields(schemaToFields(paperType.summary_schema));
    setSecondary(paperType.secondary_fields ?? []);
  }

  const updateField = (index: number, patch: Partial<SummaryFieldDef>) =>
    setFields((prev) => prev.map((f, i) => (i === index ? { ...f, ...patch } : f)));

  // A move or a removal renumbers the fields: the last save's problems no longer point at them.
  const moveField = (index: number, delta: -1 | 1) => {
    setProblems(new Map());
    setFields((prev) => {
      const j = index + delta;
      if (j < 0 || j >= prev.length) return prev;
      const a = prev[index];
      const b = prev[j];
      if (a == null || b == null) return prev;
      const next = [...prev];
      next[index] = b;
      next[j] = a;
      return next;
    });
  };

  const removeField = (index: number) => {
    setProblems(new Map());
    const removed = fields[index]?.name;
    setFields((prev) => prev.filter((_, i) => i !== index));
    if (removed) setSecondary((prev) => prev.filter((n) => n !== removed));
  };

  const toggleSecondary = (fieldName: string) =>
    setSecondary((prev) =>
      prev.includes(fieldName) ? prev.filter((n) => n !== fieldName) : [...prev, fieldName],
    );

  const onSave = () => {
    const validation = fieldProblems(fields);
    setProblems(new Map(validation.map((problem) => [problem.index, problem.message])));
    if (validation.length > 0) return;
    const body: PaperTypeUpdate = {
      name,
      description,
      summary_instructions: instructions,
      summary_schema: fieldsToSchema(fields, paperType.summary_schema),
      secondary_fields: secondary,
    };
    save.mutate(body, {
      onSuccess: (saved) => {
        setSavedVersion(saved.version);
        setProblems(new Map());
      },
    });
  };

  const history: VersionEntry[] = versions.map((v) => ({
    version: v.version,
    // The list returns the active version, so the selected item's version is the active one.
    active: v.version === paperType.version,
    createdAt: v.created_at,
    text: paperTypeVersionText(v),
  }));

  return (
    <>
      <EditorCard
        title={paperType.name}
        tags={
          <>
            <span className="font-mono text-xs text-ink-2">{paperType.key}</span>
            <Tag>v{paperType.version}</Tag>
            {paperType.active && <Tag tone="accent">active</Tag>}
          </>
        }
        description="Saving creates a new version (activated immediately) and marks dependent analysis outputs stale."
      >
        <EditorGroup label="Identity">
          <EditorField label="Name" htmlFor="pt-name">
            <Input id="pt-name" value={name} onChange={(e) => setName(e.target.value)} />
          </EditorField>
          <EditorField label="Description" htmlFor="pt-description">
            <TextArea
              id="pt-description"
              rows={3}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </EditorField>
        </EditorGroup>

        <EditorGroup label="Summary">
          <EditorField
            label="Summary instructions"
            htmlFor="pt-instructions"
            hint="How the summarizer should write this type's summary (rendered into the summarize prompt)."
          >
            <TextArea
              id="pt-instructions"
              rows={4}
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
            />
          </EditorField>
        </EditorGroup>

        <EditorGroup
          label="Summary schema fields"
          aside={
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-7"
              onClick={() => setFields((p) => [...p, { name: "", description: "", type: "text" }])}
            >
              <Plus aria-hidden />
              Add field
            </Button>
          }
        >
          <p className="-mt-2 text-xs text-ink-2">
            The ordered fields of the type-directed summary. Every field is nullable.
          </p>
          <ol className="flex flex-col gap-1.5">
            {fields.map((field, index) => {
              const problem = problems.get(index) ?? null;
              const problemId = `pt-field-${index}-problem`;
              return (
                <li key={index} className="flex flex-col gap-1 rounded-sm bg-surface-2/60 p-1.5">
                  <div className="flex items-center gap-1.5">
                    <span aria-hidden className="w-5 shrink-0 text-center text-[0.71875rem] text-ink-2 tabular-nums">
                      {index + 1}
                    </span>
                    <div className="flex shrink-0 flex-col">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        className="h-4 rounded-[4px]"
                        aria-label={`Move field ${index + 1} up`}
                        disabled={index === 0}
                        onClick={() => moveField(index, -1)}
                      >
                        <ArrowUp aria-hidden />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        className="h-4 rounded-[4px]"
                        aria-label={`Move field ${index + 1} down`}
                        disabled={index === fields.length - 1}
                        onClick={() => moveField(index, 1)}
                      >
                        <ArrowDown aria-hidden />
                      </Button>
                    </div>
                    <div className="grid min-w-0 flex-1 grid-cols-1 gap-1.5 sm:grid-cols-[minmax(0,0.8fr)_minmax(0,1.2fr)_8rem]">
                      <Input
                        aria-label={`Field ${index + 1} name`}
                        aria-invalid={problem !== null ? true : undefined}
                        aria-describedby={problem !== null ? problemId : undefined}
                        placeholder="key_idea"
                        value={field.name}
                        className="h-8 bg-surface font-mono text-xs md:text-xs dark:bg-surface"
                        onChange={(e) => updateField(index, { name: e.target.value })}
                      />
                      <Input
                        aria-label={`Field ${index + 1} description`}
                        placeholder="What this field captures"
                        value={field.description}
                        className="h-8 bg-surface dark:bg-surface"
                        onChange={(e) => updateField(index, { description: e.target.value })}
                      />
                      <Select
                        value={field.type}
                        onValueChange={(v) => updateField(index, { type: v as SummaryFieldType })}
                      >
                        <SelectTrigger
                          aria-label={`Field ${index + 1} type`}
                          size="sm"
                          className="w-full bg-surface dark:bg-surface"
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {SUMMARY_FIELD_TYPES.map((t) => (
                            <SelectItem key={t.value} value={t.value}>
                              {t.label}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      className="shrink-0 text-ink-2 hover:text-danger"
                      aria-label={`Remove field ${index + 1}`}
                      onClick={() => removeField(index)}
                    >
                      <Trash2 aria-hidden />
                    </Button>
                  </div>
                  {problem !== null && (
                    <p id={problemId} role="alert" className="pl-12 text-[0.8125rem] leading-[18px] text-danger">
                      Field {index + 1}: {problem}
                    </p>
                  )}
                </li>
              );
            })}
          </ol>
          {fields.length === 0 && <p className="text-[0.8125rem] text-ink-2">No fields yet: add one.</p>}
        </EditorGroup>

        <EditorGroup label="Secondary fields">
          <p className="-mt-2 text-xs text-ink-2">
            Extra fields included in the summary when this type is a secondary type of a paper.
          </p>
          {fields.length === 0 ? (
            <p className="text-[0.8125rem] text-ink-2">No fields yet: add one above.</p>
          ) : (
            <ul className="flex flex-wrap gap-x-5 gap-y-2">
              {fields.map((field, index) => (
                <li key={index}>
                  <label className="flex items-center gap-2 text-[0.8125rem] text-ink">
                    <input
                      type="checkbox"
                      className="size-3.5 accent-primary"
                      checked={field.name !== "" && secondary.includes(field.name)}
                      disabled={field.name === ""}
                      onChange={() => toggleSecondary(field.name)}
                    />
                    <span className={field.name === "" ? "text-ink-2" : "font-mono text-xs"}>
                      {field.name === "" ? "(unnamed field)" : field.name}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          )}
        </EditorGroup>

        <SaveBar
          error={
            problems.size > 0
              ? `Fix ${problems.size === 1 ? "the field" : `the ${problems.size} fields`} marked above.`
              : save.isError
                ? save.error instanceof Error
                  ? save.error.message
                  : "Save failed."
                : null
          }
          saved={
            savedVersion != null
              ? `Saved as version ${savedVersion} (now active); dependent outputs are marked stale.`
              : null
          }
        >
          <Button type="button" onClick={onSave} disabled={save.isPending}>
            <Save aria-hidden />
            {save.isPending ? "Saving…" : "Save (creates a new version)"}
          </Button>
        </SaveBar>
      </EditorCard>

      <VersionHistory
        versions={history}
        onActivate={(version) => activate.mutate(version)}
        activatePending={activate.isPending}
      />
    </>
  );
}
