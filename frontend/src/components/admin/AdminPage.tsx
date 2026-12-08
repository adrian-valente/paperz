/**
 * The frame of the admin pages (sprint 5, the look of slide 10): a back link to Settings ›
 * Administration (`PageBackBar`, where the paper page has its "‹ All papers"), the serif title
 * with its one-line description, and the page's content in the 700 px column, or a wider one for
 * the master–detail editors (taxonomy, prompts). `AdminSection` is a `caps`-labelled group inside
 * it.
 */

import { Link } from "@tanstack/react-router";
import { useId, type ReactNode } from "react";

import { BACK_LINK_CLASS, BackLinkLabel, PageBackBar } from "@/components/layout/back-link";
import { cn } from "@/lib/utils";

function BackToAdministration() {
  return (
    <Link to="/settings" hash="administration" className={BACK_LINK_CLASS}>
      <BackLinkLabel>Administration</BackLinkLabel>
    </Link>
  );
}

export function AdminPageFrame({
  title,
  description,
  wide = false,
  children,
}: {
  title: string;
  description: ReactNode;
  /** The wider column of the master–detail editors (a list next to the editor). */
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col">
      <PageBackBar>
        <BackToAdministration />
      </PageBackBar>
      <div className={cn("mx-auto flex w-full min-w-0 flex-col gap-7 pt-3 pb-14", wide ? "max-w-[66rem]" : "max-w-(--width-column)")}>
        <header className="flex flex-col gap-1">
          <h1 className="font-serif text-page font-semibold tracking-[-0.01em] text-ink">{title}</h1>
          <p className="max-w-[42rem] text-sm text-ink-2">{description}</p>
        </header>
        {children}
      </div>
    </section>
  );
}

/** A `caps`-labelled group of an admin page; `aside` sits at the right of the label. */
export function AdminSection({
  label,
  aside,
  children,
  className,
}: {
  label: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const labelId = useId();
  return (
    <section aria-labelledby={labelId} className={cn("flex min-w-0 flex-col gap-2", className)}>
      <div className="flex min-h-5 items-center gap-3 px-4">
        <h2 id={labelId} className="caps">
          {label}
        </h2>
        {aside != null && <div className="ml-auto text-xs text-ink-2">{aside}</div>}
      </div>
      {children}
    </section>
  );
}

/** The surface card of an admin group (14 px radius, the deck's small shadow). */
export function AdminCard({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("min-w-0 rounded-lg bg-surface shadow-sm", className)}>{children}</div>;
}
