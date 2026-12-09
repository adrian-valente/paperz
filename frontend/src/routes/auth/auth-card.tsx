/**
 * The frame of the auth pages (login, setup, invite): one centred card on the page background
 * with the app mark, a serif title, a one-line description and the form; an optional note under
 * the card, and the source attribution at the foot, visible on every screen (Semantic Scholar
 * licence, design §13.1).
 * Fields show their error inline under the input; errors that belong to no field sit above the
 * submit button (`FormError`).
 */

import { BookOpen } from "lucide-react";
import type { ComponentProps, ReactNode } from "react";

import { Attribution } from "@/components/layout/AppFooter";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

function AppMark() {
  return (
    <p className="flex items-center gap-2 text-[0.9375rem] font-[650] tracking-[-0.01em] text-ink">
      <span aria-hidden className="grid size-[22px] shrink-0 place-items-center rounded-[7px] bg-primary text-primary-foreground">
        <BookOpen className="size-[13px]" strokeWidth={2} />
      </span>
      paperz
    </p>
  );
}

export function AuthCard({
  title,
  description,
  children,
  note,
}: {
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  /** A short line under the card (how to get an account, where to go instead). */
  note?: ReactNode;
}) {
  return (
    <section className="flex w-full flex-col items-center">
      <div className="w-full rounded-lg bg-surface px-8 pt-7 pb-8 shadow-md max-[26rem]:px-6">
        <AppMark />
        <h1 className="mt-7 font-serif text-page font-semibold tracking-[-0.01em] text-ink">{title}</h1>
        {description != null && <div className="mt-1.5 text-sm text-ink-2">{description}</div>}
        {children != null && <div className="mt-6">{children}</div>}
      </div>
      {note != null && <div className="mt-5 px-2 text-center text-sm text-ink-2">{note}</div>}
      <Attribution className="mt-8 max-w-[22rem] px-2 text-center" />
    </section>
  );
}

/** A labelled input with its error (or hint) inline under it. */
export function AuthField({
  id,
  label,
  error,
  hint,
  className,
  ...inputProps
}: Omit<ComponentProps<typeof Input>, "id"> & {
  id: string;
  label: string;
  error?: string | null;
  hint?: string;
}) {
  const messageId = `${id}-message`;
  const message = error ?? hint ?? null;
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id} className="text-[0.8125rem] font-[560] text-ink">
        {label}
      </Label>
      <Input
        id={id}
        aria-invalid={error != null ? true : undefined}
        aria-describedby={message != null ? messageId : undefined}
        className={cn("h-10 bg-bg dark:bg-bg", className)}
        {...inputProps}
      />
      {message != null && (
        <p
          id={messageId}
          role={error != null ? "alert" : undefined}
          className={cn("text-[0.8125rem] leading-[18px]", error != null ? "text-danger" : "text-ink-2")}
        >
          {message}
        </p>
      )}
    </div>
  );
}

/** An error that belongs to the whole form (server answer, network), above the submit button. */
export function FormError({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="rounded-sm bg-danger-soft px-3 py-2.5 text-[0.8125rem] leading-[18px] text-danger">
      {children}
    </div>
  );
}

/** The full-width primary button that submits an auth form. */
export function SubmitButton({ pending, label, pendingLabel }: { pending: boolean; label: string; pendingLabel: string }) {
  return (
    <Button type="submit" disabled={pending} className="mt-2 h-10 w-full text-[0.875rem]">
      {pending ? pendingLabel : label}
    </Button>
  );
}
