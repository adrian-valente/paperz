/**
 * Admin: model per LLM task and bulk reprocess with a cost estimate (design §6.7, §12, §9.1).
 * T25; sprint 5 restyle (admin page frame, two `caps` groups on surface cards).
 *
 * The models table edits the LiteLLM model id per task; the bulk-reprocess dialog fetches the
 * estimate (`POST /admin/reprocess/estimate`) and shows it before confirming
 * (`POST /admin/reprocess`).
 */

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { AdminCard, AdminPageFrame, AdminSection } from "@/components/admin/AdminPage";
import { BulkReprocessDialog } from "@/components/admin/BulkReprocessDialog";
import { ModelsTable } from "@/components/admin/ModelsTable";
import { useModels } from "@/components/admin/use-admin";

export function AdminModelsPage() {
  return (
    <AdminPageFrame
      title="Models"
      description="The LiteLLM model id per task, and bulk reprocessing of analysis outputs with a cost estimate shown first."
    >
      <AdminGate>
        <ModelsAdmin />
      </AdminGate>
    </AdminPageFrame>
  );
}

function ModelsAdmin() {
  const models = useModels();
  const count = Object.keys(models.data?.models ?? {}).length;
  return (
    <>
      <AdminSection label="Model per task" aside={models.data ? `${count} task${count === 1 ? "" : "s"}` : undefined}>
        {models.isError ? (
          <AdminQueryError error={models.error} />
        ) : models.isPending ? (
          <div role="status" aria-label="Loading models" className="h-72 rounded-lg bg-surface shadow-sm motion-safe:animate-pulse" />
        ) : (
          <AdminCard>
            <ModelsTable />
          </AdminCard>
        )}
      </AdminSection>
      <AdminSection label="Bulk reprocess">
        <AdminCard className="px-5 py-4">
          <BulkReprocessDialog />
        </AdminCard>
      </AdminSection>
    </>
  );
}
