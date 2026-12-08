/**
 * Small building blocks of the settings page (sprint 5): the "admins only" tag, the panel's
 * quiet list, the show-once secret callout, the confirm dialog of destructive actions and the
 * panel error with a retry.
 */

import { Check, Copy } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

/** The small outlined tag next to an admin-only group label (as U1's Administration list). */
export function AdminsOnlyTag() {
  return (
    <span className="rounded-xs px-1.5 text-[0.65625rem] leading-[18px] font-semibold tracking-normal text-ink-2 normal-case shadow-[inset_0_0_0_1px_var(--color-line-strong)]">
      admins only
    </span>
  );
}

/** A quiet list inside a panel: one item per row, hairlines between rows. */
export function PanelList({ label, children }: { label: string; children: ReactNode }) {
  return (
    <ul aria-label={label} className="flex flex-col [&>li+li]:border-t [&>li+li]:border-line">
      {children}
    </ul>
  );
}

/** A panel's explanatory line. */
export function PanelNote({ children, className }: { children: ReactNode; className?: string }) {
  return <p className={cn("text-[0.8125rem] leading-[19px] text-ink-2", className)}>{children}</p>;
}

/** A load failure inside a panel, with a retry. */
export function PanelError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 rounded-sm bg-danger-soft px-3 py-2.5 text-[0.8125rem] text-danger">
      <span className="min-w-0 flex-1">{message}</span>
      <Button type="button" variant="outline" size="sm" className="h-7" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}

/** A secret shown once (new token, new invite link): the value selectable, with Copy. */
export function ShowOnceCallout({
  title,
  note,
  value,
  valueLabel,
}: {
  title: ReactNode;
  note?: ReactNode;
  value: string;
  valueLabel: string;
}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
    } catch {
      // Clipboard may be unavailable (permissions, non-secure context); the value stays selectable.
    }
  };
  return (
    <div role="status" className="flex flex-col gap-2 rounded-sm bg-accent-soft px-3.5 py-3">
      <p className="text-[0.8125rem] font-[560] text-accent-ink">{title}</p>
      {note != null && <p className="text-xs text-ink-2">{note}</p>}
      <div className="flex items-center gap-2">
        <Input
          readOnly
          aria-label={valueLabel}
          value={value}
          className="h-8 bg-surface font-mono text-xs dark:bg-surface"
          onFocus={(event) => event.target.select()}
        />
        <Button type="button" variant="outline" size="sm" onClick={() => void copy()}>
          {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}

/** Confirmation of a destructive action (revoke a token, revoke an invite). */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  pending,
  error,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  confirmLabel: string;
  pending: boolean;
  error: string | null;
  onConfirm: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="bg-popover sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {error !== null && (
          <p role="alert" className="text-[0.8125rem] text-danger">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" disabled={pending} onClick={onConfirm}>
            {pending ? "Revoking…" : confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
