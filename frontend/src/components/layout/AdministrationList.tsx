/**
 * The way into the admin pages (A10, slide 10 right): a short list inside Settings, admins
 * only, one row per admin page with what it holds. The admin routes keep their URLs; the
 * sidebar no longer lists them. Each row is a link named by the page, described by its line, with
 * the same geometry and type as the Settings rows above it (`DisclosureRow`: 52 px, icon, title,
 * preview, chevron), so the page reads as one set of lists. Usage opens Activity's Usage view
 * (`/queue?view=usage`, sprint 5 S2), where the LLM and external API usage live.
 */

import { Link } from "@tanstack/react-router";
import { ChartNoAxesColumn, ChevronRight, Cpu, LayoutGrid, ListTree, ScrollText, type LucideIcon } from "lucide-react";
import { useId } from "react";

import { USAGE_VIEW_SEARCH } from "@/components/queue/activity-view";

type AdminRoute = "/admin/taxonomy" | "/admin/prompts" | "/admin/models" | "/queue" | "/admin/labels";

const ADMIN_PAGES: ReadonlyArray<{
  to: AdminRoute;
  search?: Readonly<Record<string, string>>;
  title: string;
  description: string;
  icon: LucideIcon;
}> = [
  {
    to: "/admin/taxonomy",
    title: "Taxonomy",
    description: "Paper types and citation types, their versions and history",
    icon: ListTree,
  },
  {
    to: "/admin/prompts",
    title: "Prompts",
    description: "The template of every LLM task, versions and diffs",
    icon: ScrollText,
  },
  {
    to: "/admin/models",
    title: "Models",
    description: "The LiteLLM model of every task · bulk reprocess",
    icon: Cpu,
  },
  {
    to: "/queue",
    search: USAGE_VIEW_SEARCH,
    title: "Usage",
    description: "LLM cost by task, model and day · external API requests",
    icon: ChartNoAxesColumn,
  },
  {
    to: "/admin/labels",
    title: "Label pools",
    description: "Pools, auto-labelling, label existing papers, review status",
    icon: LayoutGrid,
  },
];

function AdminRow({ to, search, title, description, icon: Icon }: (typeof ADMIN_PAGES)[number]) {
  const titleId = useId();
  const descriptionId = useId();
  return (
    <li>
      <Link
        to={to}
        search={search === undefined ? undefined : { ...search }}
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        className="grid h-(--height-row) grid-cols-[1.25rem_minmax(0,8.25rem)_minmax(0,1fr)_0.875rem] items-center gap-x-3 px-4 text-ink outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-inset max-sm:grid-cols-[1.25rem_minmax(0,1fr)_0.875rem]"
      >
        <Icon aria-hidden className="size-4 text-ink-2" />
        <span id={titleId} className="truncate text-[0.90625rem] font-[560]">
          {title}
        </span>
        <span id={descriptionId} className="truncate text-[0.84375rem] text-ink-2 max-sm:hidden">
          {description}
        </span>
        <ChevronRight aria-hidden strokeWidth={2} className="size-3.5 text-ink-3" />
      </Link>
    </li>
  );
}

export function AdministrationList() {
  const headingId = useId();
  return (
    <section id="administration" aria-labelledby={headingId} className="flex scroll-mt-6 flex-col">
      <div className="flex items-center gap-2 px-4 pb-2">
        <h2 id={headingId} className="caps">
          Administration
        </h2>
        <span className="rounded-xs px-1.5 text-[0.65625rem] leading-[18px] font-semibold text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)]">
          admins only
        </span>
      </div>
      <ul className="overflow-clip rounded-lg bg-surface shadow-sm [&>li+li]:border-t [&>li+li]:border-line">
        {ADMIN_PAGES.map((page) => (
          <AdminRow key={page.to} {...page} />
        ))}
      </ul>
    </section>
  );
}
