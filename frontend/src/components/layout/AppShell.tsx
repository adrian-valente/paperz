/**
 * The authenticated app shell: sidebar (Library, Queue, Needs PDF, Settings), user menu, main
 * content area, and the attribution footer (design §13.1–13.2).
 */

import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";

import { AppFooter } from "@/components/layout/AppFooter";
import { SessionUserMenu } from "@/components/layout/UserMenu";
import { SidebarNav } from "@/components/layout/SidebarNav";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen">
      <aside className="flex w-56 shrink-0 flex-col gap-4 border-r bg-muted/40 p-4">
        <Link to="/library" className="px-2 text-lg font-bold tracking-tight">
          paperz
        </Link>
        <SidebarNav />
        <div className="mt-auto">
          <SessionUserMenu />
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <main className="flex-1 p-6">{children}</main>
        <AppFooter />
      </div>
    </div>
  );
}
