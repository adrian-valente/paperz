/**
 * Sidebar navigation for the app shell (design §9.1 main views). The route table itself lives in
 * `src/router.tsx` and is frozen; this only renders links to it.
 */

import { Link } from "@tanstack/react-router";
import { BookOpen, Inbox, ListOrdered, Network, Settings } from "lucide-react";

import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { to: "/library", label: "Library", icon: BookOpen },
  { to: "/queue", label: "Queue", icon: ListOrdered },
  { to: "/needs-pdf", label: "Needs PDF", icon: Inbox },
  { to: "/graph", label: "Graph", icon: Network },
  { to: "/settings", label: "Settings", icon: Settings },
] as const;

export function SidebarNav() {
  return (
    <nav aria-label="Main" className="flex flex-col gap-1">
      {NAV_ITEMS.map((item) => (
        <Link
          key={item.to}
          to={item.to}
          className={cn(
            "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-foreground",
          )}
          activeProps={{ className: "bg-accent font-semibold text-foreground" }}
          activeOptions={{ exact: false }}
        >
          <item.icon className="size-4" aria-hidden />
          {item.label}
        </Link>
      ))}
    </nav>
  );
}
