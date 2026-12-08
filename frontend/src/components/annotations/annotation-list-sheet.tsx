/**
 * The per-page annotation list in a sheet (sprint 5, slide 08): from the right, under the
 * reader's toolbar, or from the bottom of a window narrower than 760 px; above the attribution
 * line under the reader (`SideSheet`). Below 1100 px of viewer
 * width it is the annotations' place, one click away; beside the margin notes it is "All N", and
 * it replaces the margin while it is open (never both). Not modal: the page stays readable and
 * clickable; Esc, its close button or the toolbar toggle close it. Opening it moves the focus
 * into it; closing it returns the focus to the toggle.
 */

import type { ComponentProps, ReactNode } from "react";

import { useMediaQuery } from "@/components/layout/use-media-query";
import { SideSheet } from "@/components/primitives/side-sheet";
import { cn } from "@/lib/utils";

/** The window width under which the list comes from the bottom. */
export const BOTTOM_SHEET_QUERY = "(max-width: 759px)";

/** Marks the toolbar control that toggles the sheet (a click on it is not an outside click). */
export const LIST_TOGGLE_ATTRIBUTE = "data-annotation-list-toggle";

export function AnnotationListSheet({
  open,
  onOpenChange,
  count,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Every annotation of the paper. */
  count: number;
  children: ReactNode;
}) {
  const bottom = useMediaQuery(BOTTOM_SHEET_QUERY);
  const onInteractOutside: ComponentProps<typeof SideSheet>["onInteractOutside"] = (event) => {
    const target = event.target;
    // The toggle closes the sheet itself; the page stays usable while the list is open.
    if (target instanceof Element && target.closest(`[${LIST_TOGGLE_ATTRIBUTE}], [data-reader-page], [data-annotation-ui]`) != null) {
      event.preventDefault();
    }
  };
  return (
    <SideSheet
      open={open}
      onOpenChange={onOpenChange}
      side={bottom ? "bottom" : "right"}
      title="Annotations"
      description={count === 1 ? "1 on this paper, by page" : `${count} on this paper, by page`}
      closeLabel="Close the annotations"
      onInteractOutside={onInteractOutside}
      testId="annotation-list"
      className={cn(
        "flex flex-col",
        // Under the toolbar (the narrow window's one bar too), above the attribution line.
        !bottom && "top-[52px] max-h-[calc(100dvh-64px-var(--shell-bottom-inset,0px))]",
        !bottom && "w-[min(360px,calc(100vw-1.5rem))]",
      )}
    >
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pt-3 pb-4">{children}</div>
    </SideSheet>
  );
}
