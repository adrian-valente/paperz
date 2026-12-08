/**
 * Admin: LLM usage and cost by task, model and day, with totals and a date range
 * (`GET /admin/usage` — design §12, §9.1). T25; sprint 5 restyle (admin page frame).
 */

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { AdminPageFrame } from "@/components/admin/AdminPage";
import { UsageDashboard } from "@/components/admin/UsageDashboard";
import { useUsage } from "@/components/admin/use-admin";

export function AdminUsagePage() {
  return (
    <AdminPageFrame
      title="Usage"
      description={
        <>
          LLM calls, tokens and cost, aggregated from <span className="font-mono text-xs">llm_usage</span> by task,
          model or day.
        </>
      }
    >
      <AdminGate>
        <UsageAdmin />
      </AdminGate>
    </AdminPageFrame>
  );
}

function UsageAdmin() {
  // Probe the default grouping to surface auth/errors early; the dashboard owns its own queries.
  const probe = useUsage({ group_by: "task", from: null, to: null });
  if (probe.isError) return <AdminQueryError error={probe.error} />;
  return <UsageDashboard />;
}
