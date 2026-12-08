/**
 * Admin: prompt templates per LLM task, with version history and diff (design §12, §9.1). T25;
 * sprint 5 restyle (admin page frame, master–detail editor, history card).
 *
 * Lists the active template of every task; selecting one shows the editor (system + user Jinja2
 * templates in monospace textareas, the referenced template variables, save -> new version) and
 * the version history from `GET /admin/prompts/{task}/versions` with activate buttons.
 */

import { useState } from "react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { AdminPageFrame } from "@/components/admin/AdminPage";
import { EditorLayout, EditorList } from "@/components/admin/editor-ui";
import { PromptEditor } from "@/components/admin/PromptEditor";
import { usePrompts, type LlmTask } from "@/components/admin/use-admin";

export function AdminPromptsPage() {
  return (
    <AdminPageFrame
      wide
      title="Prompts"
      description="The prompt template per LLM task. Every save creates a new version and marks outputs produced with older versions stale."
    >
      <AdminGate>
        <PromptsAdmin />
      </AdminGate>
    </AdminPageFrame>
  );
}

function PromptsAdmin() {
  const query = usePrompts();
  const [selectedTask, setSelectedTask] = useState<LlmTask | null>(null);

  if (query.isError) return <AdminQueryError error={query.error} />;
  const items = query.data ?? [];
  const selected = items.find((i) => i.task === selectedTask) ?? items[0];

  return (
    <EditorLayout
      list={
        items.length === 0 && query.isPending ? (
          <div role="status" aria-label="Loading prompts" className="flex flex-col gap-1 motion-safe:animate-pulse">
            {[0, 1, 2, 3, 4].map((index) => (
              <div key={index} className="h-9 rounded-sm bg-surface-2" />
            ))}
          </div>
        ) : (
          <EditorList
            label="Prompt tasks"
            selectedId={selected?.task}
            onSelect={(task) => setSelectedTask(task as LlmTask)}
            items={items.map((t) => ({ id: t.task, title: t.task, meta: `v${t.version}`, mono: true }))}
          />
        )
      }
    >
      {selected && <PromptEditor key={selected.task} task={selected.task} active={selected} />}
    </EditorLayout>
  );
}
