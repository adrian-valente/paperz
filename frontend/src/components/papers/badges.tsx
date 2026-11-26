/**
 * Status badges for papers. Colors follow the lifecycle in design §5: in-progress states are
 * neutral, `needs_pdf` is a warning (the paper is parked until someone uploads a PDF), `ready`
 * is green, `failed` is destructive.
 */

import { Badge } from "@/components/ui/badge";
import type { PaperStatus, PdfStatus } from "@/components/papers/use-papers";

const STATUS_META: Record<PaperStatus, { label: string; className: string }> = {
  queued: { label: "Queued", className: "border-blue-500/40 text-blue-700 dark:text-blue-400" },
  resolving: {
    label: "Resolving",
    className: "border-blue-500/40 text-blue-700 dark:text-blue-400",
  },
  pdf_search: {
    label: "PDF search",
    className: "border-blue-500/40 text-blue-700 dark:text-blue-400",
  },
  needs_pdf: {
    label: "Needs PDF",
    className: "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  },
  parsing: {
    label: "Parsing",
    className: "border-blue-500/40 text-blue-700 dark:text-blue-400",
  },
  analyzing: {
    label: "Analyzing",
    className: "border-blue-500/40 text-blue-700 dark:text-blue-400",
  },
  exploring: {
    label: "Exploring",
    className: "border-blue-500/40 text-blue-700 dark:text-blue-400",
  },
  ready: {
    label: "Ready",
    className: "border-green-600/40 bg-green-600/10 text-green-700 dark:text-green-400",
  },
  failed: { label: "Failed", className: "border-destructive/50 text-destructive" },
};

const PDF_STATUS_META: Record<PdfStatus, { label: string; className: string }> = {
  unknown: { label: "PDF unknown", className: "text-muted-foreground" },
  searching: { label: "Searching PDF", className: "text-muted-foreground" },
  found: {
    label: "PDF found",
    className: "border-green-600/40 bg-green-600/10 text-green-700 dark:text-green-400",
  },
  not_found: { label: "No PDF", className: "border-destructive/50 text-destructive" },
  uploaded: {
    label: "PDF uploaded",
    className: "border-green-600/40 bg-green-600/10 text-green-700 dark:text-green-400",
  },
};

export function PaperStatusBadge({ status }: { status: PaperStatus }) {
  const meta = STATUS_META[status];
  return (
    <Badge variant="outline" className={meta.className}>
      {meta.label}
    </Badge>
  );
}

export function PdfStatusBadge({ status }: { status: PdfStatus }) {
  const meta = PDF_STATUS_META[status];
  return (
    <Badge variant="outline" className={meta.className}>
      {meta.label}
    </Badge>
  );
}
