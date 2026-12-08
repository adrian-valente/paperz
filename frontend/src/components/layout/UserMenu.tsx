/**
 * The signed-in user's menu (top of the sidebar footer): account link, Appearance (Light / Dark /
 * Auto, `AppearanceMenuGroup`, sprint 5 U0a) and logout. Logout POSTs
 * `/api/v1/auth/logout`, clears the query cache, and the root gate then redirects to `/login`.
 */

import { useNavigate } from "@tanstack/react-router";
import { ChevronDown, LogOut, UserRound } from "lucide-react";

import { useLogout, useSession } from "@/lib/auth";
import type { User } from "@/api/auth-api";
import { AppearanceMenuGroup } from "@/components/primitives/appearance-menu";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export function UserMenu({ user }: { user: User | null | undefined }) {
  const navigate = useNavigate();
  const logout = useLogout();

  const handleLogout = async () => {
    try {
      await logout.mutateAsync();
    } finally {
      // Even if the request failed (e.g. network), drop local state and go to /login.
      await navigate({ to: "/login" });
    }
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" className="w-full justify-between">
          <span className="flex min-w-0 items-center gap-2">
            <UserRound className="size-4 shrink-0" aria-hidden />
            <span className="truncate">{user ? user.name : "Account"}</span>
          </span>
          <ChevronDown className="size-4 shrink-0" aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        <DropdownMenuLabel className="flex flex-col">
          <span className="truncate text-sm font-medium">{user ? user.name : "Signed out"}</span>
          <span className="truncate text-xs text-muted-foreground">{user ? user.email : ""}</span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => void navigate({ to: "/settings" })}>
          Account settings
        </DropdownMenuItem>
        <AppearanceMenuGroup />
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => void handleLogout()} disabled={logout.isPending}>
          <LogOut className="size-4" aria-hidden />
          {logout.isPending ? "Logging out…" : "Log out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Reads the session itself, for places that only need the menu. */
export function SessionUserMenu() {
  const { data } = useSession();
  return <UserMenu user={data} />;
}
