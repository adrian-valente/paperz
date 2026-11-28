/**
 * Admin: prompt templates per LLM task, with version history and diff (design §12, §9.1). T25.
 *
 * Lists the active template of every task; selecting one shows the editor (system + user Jinja2
 * templates in monospace textareas, the referenced template variables, save -> new version) and
 * the version history from `GET /admin/prompts/{task}/versions` with activate buttons.
 */

import { useState } from "react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { PromptEditor } from "@/components/admin/PromptEditor";
import { usePrompts, type LlmTask } from "@/components/admin/use-admin";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

export function AdminPromptsPage() {
  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Prompts</h1>
        <p className="text-sm text-muted-foreground">
          The prompt template per LLM task. Every save creates a new version and marks outputs
          produced with older versions stale.
        </p>
      </header>
      <AdminGate>
        <PromptsAdmin />
      </AdminGate>
    </section>
  );
}

function PromptsAdmin() {
  const query = usePrompts();
  const [selectedTask, setSelectedTask] = useState<LlmTask | null>(null);

  if (query.isError) return <AdminQueryError error={query.error} />;
  const items = query.data ?? [];
  const selected = items.find((i) => i.task === selectedTask) ?? items[0];

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
      {items.length === 0 && query.isPending ? (
        <p className="text-sm text-muted-foreground">Loading prompts…</p>
      ) : (
        <ul aria-label="Prompt tasks" className="flex flex-col gap-1">
          {items.map((t) => (
            <li key={t.task}>
              <button
                type="button"
                onClick={() => setSelectedTask(t.task)}
                aria-current={selected?.task === t.task}
                className={cn(
                  "flex w-full flex-col items-start gap-0.5 rounded-md border px-3 py-2 text-left text-sm hover:bg-accent",
                  selected?.task === t.task ? "border-foreground bg-accent" : "border-border",
                )}
              >
                <span className="font-mono font-medium">{t.task}</span>
                <span className="flex items-center gap-2 text-xs text-muted-foreground">
                  <span>v{t.version}</span>
                  {t.active && <Badge variant="secondary">active</Badge>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {selected && <PromptEditor key={selected.task} task={selected.task} active={selected} />}
    </div>
  );
}
