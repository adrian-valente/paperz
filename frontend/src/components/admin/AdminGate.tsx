/**
 * Admin-only gate for the `/admin/*` pages. The admin API routes require `AdminUser` and
 * answer 403 to members; the pages also check the session client-side, so once the session is
 * known a member sees the "not allowed" panel instead of the editors.
 */

import type { ReactNode } from "react";
import { ShieldAlert, TriangleAlert } from "lucide-react";

import { useSession } from "@/lib/auth";
import { isForbidden } from "@/components/admin/use-admin";

/** The "not allowed" state: a signed-in non-admin, or a 403 from the admin API. */
function AdminNotAllowed() {
  return (
    <div role="alert" className="flex gap-3 rounded-lg bg-surface px-5 py-4 shadow-sm">
      <ShieldAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-ink-2" />
      <div className="flex flex-col gap-1">
        <p className="text-[0.875rem] font-[560] text-ink">Not allowed</p>
        <p className="text-[0.8125rem] leading-[19px] text-ink-2">
          This area is for administrators only. Your account does not have the admin role, so the API
          answers 403 to these requests.
        </p>
      </div>
    </div>
  );
}

/**
 * Renders `children` unless the signed-in user is known and not an admin. While the session is
 * still loading (or failed to load) the children render — their own queries surface a possible
 * 403 via `isForbidden`.
 */
export function AdminGate({ children }: { children: ReactNode }) {
  const { data: user } = useSession();
  if (user != null && user.role !== "admin") {
    return <AdminNotAllowed />;
  }
  return <>{children}</>;
}

/**
 * Error state for an admin query: a 403 renders the "not allowed" panel (the API refused the
 * request), anything else renders the API's error message.
 */
export function AdminQueryError({ error }: { error: unknown }) {
  if (isForbidden(error)) return <AdminNotAllowed />;
  return (
    <div role="alert" className="flex gap-3 rounded-lg bg-danger-soft px-5 py-4 text-danger">
      <TriangleAlert aria-hidden className="mt-0.5 size-4 shrink-0" />
      <div className="flex flex-col gap-1">
        <p className="text-[0.875rem] font-[560]">Request failed</p>
        <p className="text-[0.8125rem] leading-[19px]">{error instanceof Error ? error.message : "Unexpected error."}</p>
      </div>
    </div>
  );
}
