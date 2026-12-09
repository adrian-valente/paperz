/**
 * `/admin/usage`: LLM usage lives in Activity's Usage view, next to the external API usage, so
 * this URL redirects to `/queue?view=usage` (replacing the history entry).
 */

import { Navigate } from "@tanstack/react-router";

import { USAGE_VIEW_SEARCH } from "@/components/queue/activity-view";

export function AdminUsagePage() {
  return <Navigate to="/queue" search={{ ...USAGE_VIEW_SEARCH }} replace />;
}
