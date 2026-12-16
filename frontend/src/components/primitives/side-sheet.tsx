/**
 * The deck's sheets, on top of shadcn's `Sheet` (Radix Dialog), restyled through the tokens:
 *
 * - `floating` (slide 06, the graph's selected paper): a rounded card at the top right, as tall
 *   as its content (scrolling past the window height), sliding 24 px and fading (240 ms in,
 *   120 ms out). Not modal by default, so the canvas behind stays interactive (no scrim, no
 *   focus trap). `side="bottom"` docks it to the bottom of the window instead (slide 13, the
 *   narrow window), up to 62 % of its height. It always ends above the attribution line the shell
 *   draws under a full-bleed page (`--shell-bottom-inset`, set by `AppShell`).
 * - `drawer` (slide 13, the sidebar under 900 px): a full-height panel from the left over the
 *   warm scrim, 200 ms in, 120 ms out.
 *
 * The floating sheet is on the popover surface (one step above the cards in dark).
 *
 * Reduced motion: the travel is removed globally (index.css), leaving a 120 ms fade.
 */

import { X } from "lucide-react";
import type { ComponentProps, MouseEventHandler, ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import { cn } from "@/lib/utils";

export interface SideSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The sheet's title (always rendered for assistive technology; `hideTitle` hides it visually). */
  title: ReactNode;
  /** A small line above the title ("● Method · 2017 · cited by 31 in library"). */
  eyebrow?: ReactNode;
  hideTitle?: boolean;
  description?: ReactNode;
  children?: ReactNode;
  variant?: "floating" | "drawer";
  /** `bottom` is for the `floating` variant (a bottom sheet in a narrow window). */
  side?: "left" | "right" | "bottom";
  /** Default: `false` for `floating`, `true` for `drawer`. */
  modal?: boolean;
  /** Shows the close button in the corner (default true for `floating`). */
  showClose?: boolean;
  /** The close button's accessible name (default "Close"). */
  closeLabel?: string;
  /** Radix: a click or focus outside the sheet; `preventDefault()` keeps it open (the graph lets
   * the canvas decide). */
  onInteractOutside?: ComponentProps<typeof SheetContent>["onInteractOutside"];
  /** Radix: the sheet is about to focus its content; `preventDefault()` leaves the focus where it
   * is. */
  onOpenAutoFocus?: ComponentProps<typeof SheetContent>["onOpenAutoFocus"];
  /** Radix: Escape while the sheet is the top layer; `preventDefault()` keeps it open. Radix calls
   * it only for the topmost layer and does not stop propagation. */
  onEscapeKeyDown?: ComponentProps<typeof SheetContent>["onEscapeKeyDown"];
  /** On the sheet's content, in the capture phase (e.g. to note which link was clicked). */
  onClickCapture?: MouseEventHandler<HTMLDivElement>;
  /** `data-testid` of the sheet's content. */
  testId?: string;
  className?: string;
}

const VARIANT_CLASS = {
  floating: cn(
    "h-auto gap-0 overflow-y-auto rounded-xl border-0 bg-popover p-0 shadow-lg sm:max-w-none",
    "data-[state=open]:duration-(--duration-unfold) data-[state=closed]:duration-(--duration-exit) ease-out",
  ),
  drawer: cn(
    "h-full w-(--width-sidebar) max-w-[85vw] gap-0 rounded-r-xl border-0 bg-sidebar p-0 shadow-lg sm:max-w-none",
    "data-[state=open]:duration-(--duration-page) data-[state=closed]:duration-(--duration-exit) ease-out",
  ),
} as const;

/** Where the floating sheet sits; it slides 24 px instead of its full width (important: beats
 * shadcn's 100%) and fades. */
const FLOATING_FADE = "data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0";
const FLOATING_SIDE_CARD =
  "inset-y-auto top-3 max-h-[calc(100dvh-1.5rem-var(--shell-bottom-inset,0px))] w-[min(380px,calc(100vw-1.5rem))]";
const FLOATING_PLACEMENT = {
  right: cn(
    FLOATING_SIDE_CARD,
    "right-3 data-[state=open]:slide-in-from-right-6! data-[state=closed]:slide-out-to-right-6!",
    FLOATING_FADE,
  ),
  left: cn(
    FLOATING_SIDE_CARD,
    "left-3 data-[state=open]:slide-in-from-left-6! data-[state=closed]:slide-out-to-left-6!",
    FLOATING_FADE,
  ),
  bottom: cn(
    "inset-x-3 top-auto bottom-[calc(0.75rem+var(--shell-bottom-inset,0px))] max-h-[min(62dvh,560px)] w-auto",
    "data-[state=open]:slide-in-from-bottom-6! data-[state=closed]:slide-out-to-bottom-6!",
    FLOATING_FADE,
  ),
} as const;

export function SideSheet({
  open,
  onOpenChange,
  title,
  eyebrow,
  hideTitle = false,
  description,
  children,
  variant = "floating",
  side = variant === "drawer" ? "left" : "right",
  modal = variant === "drawer",
  showClose = variant === "floating",
  closeLabel = "Close",
  onInteractOutside,
  onOpenAutoFocus,
  onEscapeKeyDown,
  onClickCapture,
  testId,
  className,
}: SideSheetProps) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange} modal={modal}>
      <SheetContent
        side={side}
        showCloseButton={false}
        // No description: drop Radix's default aria-describedby (and its console warning).
        {...(description === undefined ? { "aria-describedby": undefined } : {})}
        onInteractOutside={onInteractOutside}
        onOpenAutoFocus={onOpenAutoFocus}
        onEscapeKeyDown={onEscapeKeyDown}
        onClickCapture={onClickCapture}
        data-testid={testId}
        className={cn(VARIANT_CLASS[variant], variant === "floating" && FLOATING_PLACEMENT[side], className)}
      >
        <div className={cn("flex flex-col gap-1.5", hideTitle ? "sr-only" : "px-[22px] pt-5 pr-12")}>
          {eyebrow !== undefined && <div className="text-sm text-ink-2">{eyebrow}</div>}
          <SheetTitle className="font-serif text-[1.3125rem] leading-[1.6875rem] font-semibold tracking-[-0.005em]">
            {title}
          </SheetTitle>
        </div>
        {description !== undefined && (
          // A block, so the description may hold several lines (the graph sheet's authors, then
          // year · venue), 6 px under the title like the title's own lines.
          <SheetDescription asChild>
            <div className="px-[22px] pt-1.5 pr-12 text-sm text-ink-2">{description}</div>
          </SheetDescription>
        )}
        {showClose && (
          <SheetClose asChild>
            <Button variant="ghost" size="icon-sm" className="absolute top-3 right-3 text-ink-2" aria-label={closeLabel}>
              <X aria-hidden />
            </Button>
          </SheetClose>
        )}
        {children}
      </SheetContent>
    </Sheet>
  );
}
