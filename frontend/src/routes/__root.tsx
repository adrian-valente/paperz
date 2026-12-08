/**
 * Root layout. Owned by T9 (sprint 5: U1): decides between the chrome-less auth layout (/login,
 * /setup, /invite/:token) and the authenticated app shell, gates every app route on the session,
 * and starts the SSE stream once logged in (its events are published to `useLiveEvent`).
 *
 * Redirect rule: an anonymous visitor (the auth API answered 401) is sent to `/login`, or to
 * `/setup` while no admin account exists yet. Network errors while checking the session are
 * not treated as "logged out" — the pages render and their own queries surface the failure.
 */

import { Navigate, Outlet, useRouterState } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { AppShell } from "@/components/layout/AppShell";
import { AuthLayout } from "@/components/layout/AuthLayout";
import { publishLiveEvent } from "@/components/layout/live-events";
import { useSession, useSetupRequired } from "@/lib/auth";
import { useEvents } from "@/lib/use-events";

function isAuthPath(pathname: string): boolean {
  return pathname === "/login" || pathname === "/setup" || pathname.startsWith("/invite/");
}

export function RootLayout() {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  if (isAuthPath(pathname)) {
    return (
      <AuthLayout>
        <Outlet />
      </AuthLayout>
    );
  }
  return (
    <AppGate>
      <Outlet />
    </AppGate>
  );
}

function AppGate({ children }: { children: ReactNode }) {
  const session = useSession();
  const setupRequired = useSetupRequired();

  // Live updates for the whole app while signed in (queue, paper status, exploration runs); the
  // events themselves are shared with the views that need them (the Activity page's sub-step).
  useEvents({ enabled: session.data != null, onEvent: publishLiveEvent });

  if (session.data === null) {
    const target = setupRequired.data?.setup_required ? "/setup" : "/login";
    return <Navigate to={target} replace />;
  }

  return <AppShell>{children}</AppShell>;
}
