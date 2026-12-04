/**
 * Sidebar navigation for the app shell (design §9.1 main views). The route table itself lives in
 * `src/router.tsx` and is frozen; this only renders links to it.
 *
 * The "Admin" section (taxonomy, prompts, models, usage, label pools) renders only for signed-in admins —
 * the admin API answers 403 to members, so the links are hidden from them (T25).
 */

import { Link } from "@tanstack/react-router";
import {
  BarChart3,
  BookOpen,
  Cpu,
  Inbox,
  Layers,
  ListOrdered,
  Network,
  ScrollText,
  Search,
  Settings,
  Tag,
  Tags,
} from "lucide-react";

import { useSession } from "@/lib/auth";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { to: "/library", label: "Library", icon: BookOpen },
  { to: "/search", label: "Search", icon: Search },
  { to: "/queue", label: "Queue", icon: ListOrdered },
  { to: "/needs-pdf", label: "Needs PDF", icon: Inbox },
  { to: "/graph", label: "Graph", icon: Network },
  { to: "/labels", label: "Labels", icon: Tag },
  { to: "/settings", label: "Settings", icon: Settings },
] as const;

const ADMIN_ITEMS = [
  { to: "/admin/taxonomy", label: "Taxonomy", icon: Tags },
  { to: "/admin/prompts", label: "Prompts", icon: ScrollText },
  { to: "/admin/models", label: "Models", icon: Cpu },
  { to: "/admin/usage", label: "Usage", icon: BarChart3 },
  { to: "/admin/labels", label: "Label pools", icon: Layers },
] as const;

function NavLink({ item }: { item: (typeof NAV_ITEMS)[number] | (typeof ADMIN_ITEMS)[number] }) {
  return (
    <Link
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
  );
}

export function SidebarNav() {
  const { data: user } = useSession();
  const isAdmin = user?.role === "admin";

  return (
    <nav aria-label="Main" className="flex flex-col gap-1">
      {NAV_ITEMS.map((item) => (
        <NavLink key={item.to} item={item} />
      ))}
      {isAdmin && (
        <div className="mt-4 flex flex-col gap-1">
          <p className="px-3 pb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Admin
          </p>
          {ADMIN_ITEMS.map((item) => (
            <NavLink key={item.to} item={item} />
          ))}
        </div>
      )}
    </nav>
  );
}
