/**
 * Paper-type editor (admin taxonomy, design §4.4/§6.5). Edits the description, the summary
 * schema as an ordered list of fields (name, description, type), the summary instructions and
 * the secondary fields (multi-select of the schema's fields). Saving sends
 * `PUT /admin/taxonomy/paper-types/{key}`, which creates `version + 1` (active) and marks
 * dependent outputs stale; the version history with a diff sits below the form.
 */

import { useState } from "react";
import { ArrowDown, ArrowUp, Plus, Save, Trash2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Field, TextArea } from "@/components/admin/fields";
import {
  SUMMARY_FIELD_TYPES,
  fieldsToSchema,
  schemaToFields,
  validateFields,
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
  const [errors, setErrors] = useState<string[]>([]);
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

  const moveField = (index: number, delta: -1 | 1) =>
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

  const removeField = (index: number) => {
    const removed = fields[index]?.name;
    setFields((prev) => prev.filter((_, i) => i !== index));
    if (removed) setSecondary((prev) => prev.filter((n) => n !== removed));
  };

  const toggleSecondary = (fieldName: string) =>
    setSecondary((prev) =>
      prev.includes(fieldName) ? prev.filter((n) => n !== fieldName) : [...prev, fieldName],
    );

  const onSave = () => {
    const validation = validateFields(fields);
    setErrors(validation);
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
        setErrors([]);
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
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          <span className="font-mono">{paperType.key}</span>
          <Badge variant="secondary">v{paperType.version}</Badge>
          {paperType.active && <Badge>active</Badge>}
        </CardTitle>
        <CardDescription>
          Paper type. Saving creates a new version (activated immediately) and marks dependent
          analysis outputs stale.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        <Field label="Name" htmlFor="pt-name">
          <Input id="pt-name" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Description" htmlFor="pt-description">
          <TextArea
            id="pt-description"
            rows={3}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        <Field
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
        </Field>

        <section aria-label="Summary schema fields" className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">Summary schema fields</h3>
            <Button type="button" variant="outline" size="sm" onClick={() => setFields((p) => [...p, { name: "", description: "", type: "text" }])}>
              <Plus aria-hidden />
              Add field
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            The ordered fields of the type-directed summary. Every field is nullable.
          </p>
          <ul className="flex flex-col gap-2">
            {fields.map((field, index) => (
              <li key={index} className="flex items-start gap-2 rounded-md border p-2">
                <div className="flex flex-col gap-1 pt-1">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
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
                    aria-label={`Move field ${index + 1} down`}
                    disabled={index === fields.length - 1}
                    onClick={() => moveField(index, 1)}
                  >
                    <ArrowDown aria-hidden />
                  </Button>
                </div>
                <div className="grid flex-1 grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_9rem]">
                  <Input
                    aria-label={`Field ${index + 1} name`}
                    placeholder="key_idea"
                    value={field.name}
                    onChange={(e) => updateField(index, { name: e.target.value })}
                  />
                  <Input
                    aria-label={`Field ${index + 1} description`}
                    placeholder="What this field captures"
                    value={field.description}
                    onChange={(e) => updateField(index, { description: e.target.value })}
                  />
                  <Select
                    value={field.type}
                    onValueChange={(v) => updateField(index, { type: v as SummaryFieldType })}
                  >
                    <SelectTrigger aria-label={`Field ${index + 1} type`} className="w-full">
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
                  aria-label={`Remove field ${index + 1}`}
                  onClick={() => removeField(index)}
                >
                  <Trash2 aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
        </section>

        <section aria-label="Secondary fields" className="flex flex-col gap-2">
          <h3 className="text-sm font-semibold">Secondary fields</h3>
          <p className="text-xs text-muted-foreground">
            Extra fields included in the summary when this type is a secondary type of a paper.
          </p>
          {fields.length === 0 ? (
            <p className="text-sm text-muted-foreground">No fields yet — add one above.</p>
          ) : (
            <ul className="flex flex-wrap gap-x-4 gap-y-2">
              {fields.map((field, index) => (
                <li key={index}>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={field.name !== "" && secondary.includes(field.name)}
                      disabled={field.name === ""}
                      onChange={() => toggleSecondary(field.name)}
                    />
                    {field.name === "" ? "(unnamed field)" : field.name}
                  </label>
                </li>
              ))}
            </ul>
          )}
        </section>

        {errors.length > 0 && (
          <ul role="alert" className="flex flex-col gap-1">
            {errors.map((e) => (
              <li key={e} className="text-sm text-destructive">
                {e}
              </li>
            ))}
          </ul>
        )}
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">
            {save.error instanceof Error ? save.error.message : "Save failed."}
          </p>
        )}
        {savedVersion != null && (
          <p className="text-sm text-green-700 dark:text-green-400">
            Saved as version {savedVersion} (now active); dependent outputs are marked stale.
          </p>
        )}
        <div>
          <Button type="button" onClick={onSave} disabled={save.isPending}>
            <Save aria-hidden />
            {save.isPending ? "Saving…" : "Save (creates a new version)"}
          </Button>
        </div>

        <VersionHistory
          versions={history}
          onActivate={(version) => activate.mutate(version)}
          activatePending={activate.isPending}
        />
      </CardContent>
    </Card>
  );
}
