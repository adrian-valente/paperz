/**
 * Admin-only gate for the `/admin/*` pages (T25). The admin API routes require `AdminUser` and
 * answer 403 to members; the pages also check the session client-side so a member never sees the
 * editors (nor fires their queries) at all.
 */

import type { ReactNode } from "react";
import { ShieldAlert, TriangleAlert } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { useSession } from "@/lib/auth";
import { isForbidden } from "@/components/admin/use-admin";

/** The "not allowed" state: a signed-in non-admin, or a 403 from the admin API. */
export function AdminNotAllowed() {
  return (
    <Alert>
      <ShieldAlert aria-hidden />
      <AlertTitle>Not allowed</AlertTitle>
      <AlertDescription>
        This area is for administrators only. Your account does not have the admin role, so the API
        answers 403 to these requests.
      </AlertDescription>
    </Alert>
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
    <Alert variant="destructive">
      <TriangleAlert aria-hidden />
      <AlertTitle>Request failed</AlertTitle>
      <AlertDescription>{error instanceof Error ? error.message : "Unexpected error."}</AlertDescription>
    </Alert>
  );
}
