/**
 * Route table. Frozen: fill in your page components under src/routes/<area>/ instead of
 * editing this file (see CONTRIBUTING.md).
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
import { AdminLabelsPage } from "@/routes/admin/AdminLabelsPage";
import { AdminModelsPage } from "@/routes/admin/AdminModelsPage";
import { AdminPromptsPage } from "@/routes/admin/AdminPromptsPage";
import { AdminTaxonomyPage } from "@/routes/admin/AdminTaxonomyPage";
import { AdminUsagePage } from "@/routes/admin/AdminUsagePage";
import { InvitePage } from "@/routes/auth/InvitePage";
import { LoginPage } from "@/routes/auth/LoginPage";
import { SetupPage } from "@/routes/auth/SetupPage";
import { ChatPage } from "@/routes/chat/ChatPage";
import { GraphPage } from "@/routes/graph/GraphPage";
import { LabelPage } from "@/routes/labels/LabelPage";
import { LabelsPage } from "@/routes/labels/LabelsPage";
import { validateGraphSearch } from "@/routes/graph/graph-search";
import { LibraryPage } from "@/routes/library/LibraryPage";
import { NeedsPdfPage } from "@/routes/needs-pdf/NeedsPdfPage";
import { PaperPage } from "@/routes/papers/PaperPage";
import { QueuePage } from "@/routes/queue/QueuePage";
import { ReaderPage } from "@/routes/reader/ReaderPage";
import { validateReaderSearch } from "@/routes/reader/reader-search";
import { SearchPage } from "@/routes/search/SearchPage";
import { validateSearchPageSearch } from "@/routes/search/search-params";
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
const graphRoute = createRoute({
  getParentRoute,
  path: "/graph",
  component: GraphPage,
  validateSearch: validateGraphSearch,
});
const adminTaxonomyRoute = createRoute({
  getParentRoute,
  path: "/admin/taxonomy",
  component: AdminTaxonomyPage,
});
const adminPromptsRoute = createRoute({
  getParentRoute,
  path: "/admin/prompts",
  component: AdminPromptsPage,
});
const adminModelsRoute = createRoute({ getParentRoute, path: "/admin/models", component: AdminModelsPage });
const adminUsageRoute = createRoute({ getParentRoute, path: "/admin/usage", component: AdminUsagePage });
const labelsRoute = createRoute({ getParentRoute, path: "/labels", component: LabelsPage });
const labelRoute = createRoute({ getParentRoute, path: "/labels/$labelId", component: LabelPage });
const adminLabelsRoute = createRoute({ getParentRoute, path: "/admin/labels", component: AdminLabelsPage });
const readerRoute = createRoute({
  getParentRoute,
  path: "/papers/$paperId/read",
  component: ReaderPage,
  validateSearch: validateReaderSearch,
});
const chatRoute = createRoute({ getParentRoute, path: "/chat", component: ChatPage });
const chatConversationRoute = createRoute({
  getParentRoute,
  path: "/chat/$conversationId",
  component: ChatPage,
});
const searchRoute = createRoute({
  getParentRoute,
  path: "/search",
  component: SearchPage,
  validateSearch: validateSearchPageSearch,
});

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
  graphRoute,
  adminTaxonomyRoute,
  adminPromptsRoute,
  adminModelsRoute,
  adminUsageRoute,
  labelsRoute,
  labelRoute,
  adminLabelsRoute,
  readerRoute,
  searchRoute,
  chatRoute,
  chatConversationRoute,
]);

export function createAppRouter(queryClient: QueryClient, history?: RouterHistory) {
  return createRouter({ routeTree, context: { queryClient }, history, defaultPreload: "intent" });
}

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}
