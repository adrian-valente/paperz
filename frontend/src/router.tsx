/**
 * Route table for sprint 1. Owned by T0 and frozen: tasks fill in their page components under
 * src/routes/<area>/ instead of editing this file (planning/2026-11-26-sprint.md).
 */
import type { QueryClient } from "@tanstack/react-query";
import {
  createRootRouteWithContext,
  createRoute,
  createRouter,
  redirect,
  type RouterHistory,
} from "@tanstack/react-router";

import { RootLayout } from "@/routes/__root";
import { InvitePage } from "@/routes/auth/InvitePage";
import { LoginPage } from "@/routes/auth/LoginPage";
import { SetupPage } from "@/routes/auth/SetupPage";
import { LibraryPage } from "@/routes/library/LibraryPage";
import { NeedsPdfPage } from "@/routes/needs-pdf/NeedsPdfPage";
import { PaperPage } from "@/routes/papers/PaperPage";
import { QueuePage } from "@/routes/queue/QueuePage";
import { SettingsPage } from "@/routes/settings/SettingsPage";

export interface RouterContext {
  queryClient: QueryClient;
}

const rootRoute = createRootRouteWithContext<RouterContext>()({ component: RootLayout });

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: () => {
    throw redirect({ to: "/library" });
  },
});

// Routes are spelled out (no helper) so TanStack Router keeps each literal path type.
const getParentRoute = () => rootRoute;
const loginRoute = createRoute({ getParentRoute, path: "/login", component: LoginPage });
const setupRoute = createRoute({ getParentRoute, path: "/setup", component: SetupPage });
const inviteRoute = createRoute({ getParentRoute, path: "/invite/$token", component: InvitePage });
const settingsRoute = createRoute({ getParentRoute, path: "/settings", component: SettingsPage });
const libraryRoute = createRoute({ getParentRoute, path: "/library", component: LibraryPage });
const paperRoute = createRoute({ getParentRoute, path: "/papers/$paperId", component: PaperPage });
const needsPdfRoute = createRoute({ getParentRoute, path: "/needs-pdf", component: NeedsPdfPage });
const queueRoute = createRoute({ getParentRoute, path: "/queue", component: QueuePage });

export const routeTree = rootRoute.addChildren([
  indexRoute,
  loginRoute,
  setupRoute,
  inviteRoute,
  settingsRoute,
  libraryRoute,
  paperRoute,
  needsPdfRoute,
  queueRoute,
]);

export function createAppRouter(queryClient: QueryClient, history?: RouterHistory) {
  return createRouter({ routeTree, context: { queryClient }, history, defaultPreload: "intent" });
}

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}
