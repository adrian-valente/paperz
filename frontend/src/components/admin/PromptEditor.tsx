/**
 * Prompt-template editor (admin, design §12): per LLM task, the `system` and `user` Jinja2
 * templates in monospace textareas. Saving sends `PUT /admin/prompts/{task}` (creates
 * `version + 1`, active, marks outputs stale); the version history comes from
 * `GET /admin/prompts/{task}/versions` and shows a diff, with activate buttons for older
 * versions. The variables referenced by the templates are listed next to the editor.
 */

import { useState } from "react";
import { Save } from "lucide-react";

import { Button } from "@/components/ui/button";
import { EditorCard, EditorField, EditorGroup, SaveBar, Tag } from "@/components/admin/editor-ui";
import { TextArea } from "@/components/admin/fields";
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

  const systemError = system.trim() === "" ? "The system template cannot be empty." : null;
  const userError = user.trim() === "" ? "The user template cannot be empty." : null;

  return (
    <>
      <EditorCard
        title={<span className="font-mono text-[0.96875rem]">{task}</span>}
        tags={
          <>
            {active && <Tag>v{active.version}</Tag>}
            {active?.active && <Tag tone="accent">active</Tag>}
          </>
        }
        description="System and user are Jinja2 templates. Saving creates a new version (activated immediately) and marks outputs produced with older versions stale."
      >
        <EditorGroup label="Template">
          <EditorField
            label="System prompt"
            htmlFor="prompt-system"
            error={systemError}
            errorId="prompt-system-error"
          >
            <TextArea
              id="prompt-system"
              rows={6}
              className="font-mono text-xs leading-[18px]"
              aria-invalid={systemError !== null ? true : undefined}
              aria-describedby={systemError !== null ? "prompt-system-error" : undefined}
              value={system}
              onChange={(e) => setSystem(e.target.value)}
            />
          </EditorField>
          <EditorField label="User prompt" htmlFor="prompt-user" error={userError} errorId="prompt-user-error">
            <TextArea
              id="prompt-user"
              rows={14}
              className="font-mono text-xs leading-[18px]"
              aria-invalid={userError !== null ? true : undefined}
              aria-describedby={userError !== null ? "prompt-user-error" : undefined}
              value={user}
              onChange={(e) => setUser(e.target.value)}
            />
          </EditorField>
        </EditorGroup>
        <EditorGroup label="Template variables">
          {variables.length > 0 ? (
            <div className="-mt-1 flex flex-wrap items-center gap-1.5">
              {variables.map((v) => (
                <code
                  key={v}
                  className="inline-flex h-6 items-center rounded-xs bg-surface-2 px-2 font-mono text-[0.71875rem] text-ink"
                >
                  {v}
                </code>
              ))}
            </div>
          ) : (
            <p className="-mt-1 text-[0.8125rem] text-ink-2">The templates use no variables.</p>
          )}
        </EditorGroup>
        <SaveBar
          error={save.isError ? (save.error instanceof Error ? save.error.message : "Save failed.") : null}
          saved={
            savedVersion != null ? `Saved as version ${savedVersion} (now active); older outputs are marked stale.` : null
          }
        >
          <Button
            type="button"
            onClick={onSave}
            disabled={save.isPending || systemError !== null || userError !== null}
          >
            <Save aria-hidden />
            {save.isPending ? "Saving…" : "Save (creates a new version)"}
          </Button>
        </SaveBar>
      </EditorCard>
      {versionsQuery.isError ? (
        <p role="alert" className="rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
          {versionsQuery.error instanceof Error ? versionsQuery.error.message : "Could not load versions."}
        </p>
      ) : (
        <VersionHistory
          versions={versions}
          onActivate={(version) => activate.mutate(version)}
          activatePending={activate.isPending}
        />
      )}
    </>
  );
}
