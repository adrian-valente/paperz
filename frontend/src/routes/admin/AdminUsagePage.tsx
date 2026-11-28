/**
 * Admin: LLM usage and cost by task, model and day, with totals and a date range
 * (`GET /admin/usage` — design §12, §9.1). T25.
 */

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { UsageDashboard } from "@/components/admin/UsageDashboard";
import { useUsage } from "@/components/admin/use-admin";

export function AdminUsagePage() {
  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Usage</h1>
        <p className="text-sm text-muted-foreground">
          LLM calls, tokens and cost, aggregated from <span className="font-mono">llm_usage</span> by
          task, model or day.
        </p>
      </header>
      <AdminGate>
        <UsageAdmin />
      </AdminGate>
    </section>
  );
}

function UsageAdmin() {
  // Probe the default grouping to surface auth/errors early; the dashboard owns its own queries.
  const probe = useUsage({ group_by: "task", from: null, to: null });
  if (probe.isError) return <AdminQueryError error={probe.error} />;
  return <UsageDashboard />;
}
