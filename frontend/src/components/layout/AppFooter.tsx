/**
 * The source attributions required by the data licenses (G5; design §13.1–13.2): S2 API license
 * §4 ("Paper data from Semantic Scholar", no S2 logo or marks) and the arXiv acknowledgement.
 * At the foot of the sidebar (A1); while the sidebar is a rail or a drawer, at the end of the page
 * instead, so it stays on every screen.
 */

import { cn } from "@/lib/utils";

const LINK_CLASS =
  "underline decoration-line-strong underline-offset-2 transition-colors duration-(--duration-fast) hover:text-ink";

function SourceLink({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className={LINK_CLASS}>
      {children}
    </a>
  );
}

export function Attribution({ className }: { className?: string }) {
  return (
    <p className={cn("text-[0.6875rem] leading-[14px] text-ink-2", className)}>
      Paper data from <SourceLink href="https://www.semanticscholar.org/">Semantic Scholar</SourceLink>,{" "}
      <SourceLink href="https://www.crossref.org/">Crossref</SourceLink>,{" "}
      <SourceLink href="https://arxiv.org/">arXiv</SourceLink> and{" "}
      <SourceLink href="https://datacite.org/">DataCite</SourceLink>. Thank you to arXiv for use
      of its open access interoperability.
    </p>
  );
}

/** The attribution at the end of the page (rail and drawer layouts); `compact`: one 28 px line
 * under a full-bleed page, which does not scroll (`COMPACT_FOOTER_HEIGHT`; sheets end above it). */
export function AppFooter({ compact = false, className }: { compact?: boolean; className?: string }) {
  return (
    <footer
      className={cn(compact ? "flex h-7 shrink-0 items-center border-t border-line px-6" : "px-6 pt-2 pb-5", className)}
    >
      <Attribution className={compact ? "min-w-0 truncate" : "max-w-xl"} />
    </footer>
  );
}
