/**
 * The keyboard help (`?`, or "Keyboard shortcuts" in the user menu): a small dialog listing the
 * shortcuts of `shortcuts.ts`, grouped by where they work.
 */

import { Fragment } from "react";

import { keyLabel, SHORTCUT_GROUPS, isApplePlatform } from "@/components/layout/shortcuts";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";

function Keycap({ children }: { children: string }) {
  return (
    <kbd className="inline-grid h-[22px] min-w-[22px] place-items-center rounded-xs bg-surface px-1.5 font-sans text-[0.71875rem] font-semibold text-ink-2 shadow-[inset_0_0_0_1px_var(--color-line-strong)]">
      {children}
    </kbd>
  );
}

export function KeyboardHelp({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const apple = isApplePlatform();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[calc(100dvh-3rem)] gap-0 overflow-y-auto rounded-lg border-0 bg-popover p-0 sm:max-w-[440px]">
        <DialogHeader className="gap-1 px-6 pt-5 pb-3 text-left">
          <DialogTitle className="text-[1.0625rem] font-semibold">Keyboard shortcuts</DialogTitle>
          <DialogDescription className="text-[0.8125rem] text-ink-2">
            They work when the cursor is not in a text field.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4 px-6 pb-6">
          {SHORTCUT_GROUPS.map((group) => (
            <section key={group.title} aria-label={group.title}>
              <h3 className="caps pb-1.5">{group.title}</h3>
              <dl className="divide-y divide-line">
                {group.shortcuts.map((shortcut) => (
                  <div key={shortcut.label} className="flex min-h-9 items-center justify-between gap-4 py-1.5">
                    <dt className="text-[0.84375rem] text-ink">{shortcut.label}</dt>
                    <dd className="flex shrink-0 items-center gap-1 text-xs text-ink-2">
                      {shortcut.keys.map((chord, index) => (
                        <Fragment key={chord.join("+")}>
                          {index > 0 && <span className="px-0.5">or</span>}
                          {chord.map((key) => (
                            <Keycap key={key}>{keyLabel(key, apple)}</Keycap>
                          ))}
                        </Fragment>
                      ))}
                    </dd>
                  </div>
                ))}
              </dl>
            </section>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
