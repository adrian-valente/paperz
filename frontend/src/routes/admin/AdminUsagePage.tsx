/**
 * `/admin/usage` (T25): LLM usage moved into Activity's Usage view with the external API usage
 * (sprint 5 S2), so the old URL redirects to `/queue?view=usage` (replacing the history entry).
 * The route itself stays in the frozen route table.
 */

import { Navigate } from "@tanstack/react-router";

import { USAGE_VIEW_SEARCH } from "@/components/queue/activity-view";

export function AdminUsagePage() {
  return <Navigate to="/queue" search={{ ...USAGE_VIEW_SEARCH }} replace />;
}
