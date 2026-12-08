/**
 * Centered, chrome-less layout for the auth pages (/login, /setup, /invite/:token): no sidebar,
 * no footer. The page draws its own card, with the app mark, and the source attribution under it
 * (`routes/auth/auth-card.tsx`).
 */

import type { ReactNode } from "react";

export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-bg px-4 py-10">
      <div className="w-full max-w-[25rem]">{children}</div>
    </div>
  );
}
