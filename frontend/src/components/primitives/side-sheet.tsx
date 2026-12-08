/**
 * The deck's sheets, on top of shadcn's `Sheet` (Radix Dialog), restyled through the tokens:
 *
 * - `floating` (slide 06, the graph's selected paper): a rounded card at the top right, as tall
 *   as its content (scrolling past the window height), sliding 24 px and fading (240 ms in,
 *   120 ms out). Not modal by default, so the canvas behind stays interactive (no scrim, no
 *   focus trap).
 * - `drawer` (slide 13, the sidebar under 900 px): a full-height panel from the left over the
 *   warm scrim, 200 ms in, 120 ms out.
 *
 * Reduced motion: the travel is removed globally (index.css), leaving a 120 ms fade.
 */

import { X } from "lucide-react";
import type { ReactNode } from "react";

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
  side?: "left" | "right";
  /** Default: `false` for `floating`, `true` for `drawer`. */
  modal?: boolean;
  /** Shows the close button in the corner (default true for `floating`). */
  showClose?: boolean;
  className?: string;
}

const VARIANT_CLASS = {
  floating: cn(
    "inset-y-auto top-3 h-auto max-h-[calc(100dvh-1.5rem)] w-[min(380px,calc(100vw-1.5rem))] gap-0 overflow-y-auto rounded-xl border-0 bg-surface p-0 shadow-lg sm:max-w-none",
    "data-[state=open]:duration-(--duration-unfold) data-[state=closed]:duration-(--duration-exit) ease-out",
  ),
  drawer: cn(
    "h-full w-(--width-sidebar) max-w-[85vw] gap-0 rounded-r-xl border-0 bg-sidebar p-0 shadow-lg sm:max-w-none",
    "data-[state=open]:duration-(--duration-page) data-[state=closed]:duration-(--duration-exit) ease-out",
  ),
} as const;

/** The floating sheet slides 24 px instead of its full width (important: beats shadcn's 100%). */
const FLOATING_SLIDE = {
  right:
    "right-3 data-[state=open]:slide-in-from-right-6! data-[state=closed]:slide-out-to-right-6! data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0",
  left: "left-3 data-[state=open]:slide-in-from-left-6! data-[state=closed]:slide-out-to-left-6! data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0",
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
  className,
}: SideSheetProps) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange} modal={modal}>
      <SheetContent
        side={side}
        showCloseButton={false}
        // No description: drop Radix's default aria-describedby (and its console warning).
        {...(description === undefined ? { "aria-describedby": undefined } : {})}
        className={cn(VARIANT_CLASS[variant], variant === "floating" && FLOATING_SLIDE[side], className)}
      >
        <div className={cn("flex flex-col gap-1.5", hideTitle ? "sr-only" : "px-[22px] pt-5 pr-12")}>
          {eyebrow !== undefined && <div className="text-sm text-ink-2">{eyebrow}</div>}
          <SheetTitle className="font-serif text-[1.3125rem] leading-[1.6875rem] font-semibold tracking-[-0.005em]">
            {title}
          </SheetTitle>
        </div>
        {description !== undefined && (
          <SheetDescription className="px-[22px] pt-1 text-sm text-ink-2">{description}</SheetDescription>
        )}
        {showClose && (
          <SheetClose asChild>
            <Button variant="ghost" size="icon-sm" className="absolute top-3 right-3 text-ink-2" aria-label="Close">
              <X aria-hidden />
            </Button>
          </SheetClose>
        )}
        {children}
      </SheetContent>
    </Sheet>
  );
}
