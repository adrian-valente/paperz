/**
 * The paper pages' short confirmation toast: a fixed card at the bottom of the window (it never
 * moves the page). While the pointer or the focus is in it, `onHold(true)` keeps it up (a link
 * inside stays reachable). `useToast` (in `paper-toast.ts`) owns the state and the timer.
 */

import type { ReactNode } from "react";

export function ToastCard({ message, onHold }: { message: ReactNode; onHold: (held: boolean) => void }) {
  return (
    <div
      role="status"
      onPointerEnter={() => onHold(true)}
      onPointerLeave={() => onHold(false)}
      onFocus={() => onHold(true)}
      onBlur={() => onHold(false)}
      className="fixed right-4 bottom-4 z-50 rounded-md bg-surface px-3 py-2 text-sm text-ink shadow-md"
    >
      {message}
    </div>
  );
}
