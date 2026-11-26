/**
 * Centered, chrome-less layout for the auth pages (/login, /setup, /invite/:token): no sidebar,
 * no footer attributions — the user is not in the library yet.
 */

import type { ReactNode } from "react";

export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/40 p-4">
      <div className="w-full max-w-sm">
        <p className="mb-4 text-center text-lg font-bold tracking-tight">paperz</p>
        {children}
      </div>
    </div>
  );
}
