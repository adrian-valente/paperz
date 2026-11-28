/**
 * Prompt-template editor (admin, design §12): per LLM task, the `system` and `user` Jinja2
 * templates in monospace textareas. Saving sends `PUT /admin/prompts/{task}` (creates
 * `version + 1`, active, marks outputs stale); the version history comes from
 * `GET /admin/prompts/{task}/versions` and shows a diff, with activate buttons for older
 * versions. The variables referenced by the templates are listed next to the editor.
 */

import { useState } from "react";
import { Save } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, TextArea } from "@/components/admin/fields";
import { extractTemplateVariables } from "@/components/admin/template-vars";
import { VersionHistory, type VersionEntry } from "@/components/admin/VersionHistory";
import { promptVersionText } from "@/components/admin/version-text";
import {
  useActivatePrompt,
  usePromptVersions,
  useSavePrompt,
  type LlmTask,
  type PromptTemplateOut,
} from "@/components/admin/use-admin";

export function PromptEditor({
  task,
  active,
}: {
  task: LlmTask;
  active: PromptTemplateOut | undefined;
}) {
  const versionsQuery = usePromptVersions(task);
  const save = useSavePrompt(task);
  const activate = useActivatePrompt(task);

  const [system, setSystem] = useState(active?.system ?? "");
  const [user, setUser] = useState(active?.user ?? "");
  const [savedVersion, setSavedVersion] = useState<number | null>(null);

  const variables = extractTemplateVariables(`${system}\n${user}`);

  const onSave = () => {
    save.mutate(
      { system, user },
      { onSuccess: (saved) => setSavedVersion(saved.version) },
    );
  };

  const versions: VersionEntry[] = (versionsQuery.data ?? []).map((v) => ({
    version: v.version,
    active: v.active,
    createdAt: v.created_at,
    text: promptVersionText(v),
  }));

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          <span className="font-mono">{task}</span>
          {active && <Badge variant="secondary">v{active.version}</Badge>}
          {active?.active && <Badge>active</Badge>}
        </CardTitle>
        <CardDescription>
          Prompt template for this task (`system` and `user` are Jinja2 templates). Saving creates a
          new version (activated immediately) and marks outputs produced with older versions stale.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        {variables.length > 0 && (
          <div className="flex flex-wrap items-center gap-1">
            <span className="text-xs font-medium text-muted-foreground">Template variables:</span>
            {variables.map((v) => (
              <Badge key={v} variant="outline" className="font-mono">
                {v}
              </Badge>
            ))}
          </div>
        )}
        <Field label="System prompt" htmlFor="prompt-system">
          <TextArea
            id="prompt-system"
            rows={6}
            className="font-mono text-xs"
            value={system}
            onChange={(e) => setSystem(e.target.value)}
          />
        </Field>
        <Field label="User prompt" htmlFor="prompt-user">
          <TextArea
            id="prompt-user"
            rows={14}
            className="font-mono text-xs"
            value={user}
            onChange={(e) => setUser(e.target.value)}
          />
        </Field>
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">
            {save.error instanceof Error ? save.error.message : "Save failed."}
          </p>
        )}
        {savedVersion != null && (
          <p className="text-sm text-green-700 dark:text-green-400">
            Saved as version {savedVersion} (now active); older outputs are marked stale.
          </p>
        )}
        <div>
          <Button
            type="button"
            onClick={onSave}
            disabled={save.isPending || system.trim() === "" || user.trim() === ""}
          >
            <Save aria-hidden />
            {save.isPending ? "Saving…" : "Save (creates a new version)"}
          </Button>
        </div>
        {versionsQuery.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {versionsQuery.error instanceof Error ? versionsQuery.error.message : "Could not load versions."}
          </p>
        ) : (
          <VersionHistory
            versions={versions}
            onActivate={(version) => activate.mutate(version)}
            activatePending={activate.isPending}
          />
        )}
      </CardContent>
    </Card>
  );
}
