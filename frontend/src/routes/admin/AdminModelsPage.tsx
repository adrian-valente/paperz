/**
 * Admin: model per LLM task and bulk reprocess with a cost estimate (design §6.7, §12, §9.1).
 * T25.
 *
 * The models table edits the LiteLLM model id per task; the bulk-reprocess dialog fetches the
 * estimate (`POST /admin/reprocess/estimate`) and shows it before confirming
 * (`POST /admin/reprocess`).
 */

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { BulkReprocessDialog } from "@/components/admin/BulkReprocessDialog";
import { ModelsTable } from "@/components/admin/ModelsTable";
import { useModels } from "@/components/admin/use-admin";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function AdminModelsPage() {
  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Models</h1>
        <p className="text-sm text-muted-foreground">
          The LiteLLM model id per task, and bulk reprocessing of analysis outputs with a cost
          estimate shown first.
        </p>
      </header>
      <AdminGate>
        <ModelsAdmin />
      </AdminGate>
    </section>
  );
}

function ModelsAdmin() {
  const models = useModels();
  return (
    <div className="flex flex-col gap-6">
      {models.isError ? (
        <AdminQueryError error={models.error} />
      ) : models.isPending ? (
        <p className="text-sm text-muted-foreground">Loading models…</p>
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>Model per task</CardTitle>
            <CardDescription>
              Model ids are LiteLLM ids (e.g. <span className="font-mono">mistral/mistral-large-4</span>);
              changes apply to new calls without a restart.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ModelsTable />
          </CardContent>
        </Card>
      )}
      <Card>
        <CardHeader>
          <CardTitle>Bulk reprocess</CardTitle>
          <CardDescription>
            Re-run analysis for stale, never-analyzed or all PDF-backed papers. The estimated cost is
            shown before anything is enqueued; the papers go through the queue (priority 80), one at
            a time.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <BulkReprocessDialog />
        </CardContent>
      </Card>
    </div>
  );
}
