/**
 * The signed-in user's menu at the foot of the sidebar (G4; A11, slides 02, 10 and 13): the
 * trigger shows the initials, name and role; the menu has Account, Settings and admin (admins),
 * Keyboard shortcuts, Appearance (Light / Dark / Auto, U0a's `AppearanceMenuGroup`) and Log out.
 * Logout POSTs `/api/v1/auth/logout`, clears the query cache, and the root gate then redirects
 * to `/login`. In the rail the trigger is the initials alone.
 */

import { useNavigate } from "@tanstack/react-router";
import { ChevronsUpDown, Keyboard, LogOut, Settings, UserRound } from "lucide-react";

import { useLogout, useSession } from "@/lib/auth";
import type { User } from "@/api/auth-api";
import { useShell } from "@/components/layout/shell-context";
import { AppearanceMenuGroup } from "@/components/primitives/appearance-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

/** "Adrian Valente" → "AV"; one word → its first two letters. */
function initials(name: string | null | undefined): string {
  const words = (name ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0]!.slice(0, 2).toUpperCase();
  return `${words[0]![0] ?? ""}${words[words.length - 1]![0] ?? ""}`.toUpperCase();
}

function roleLabel(user: User | null | undefined): string {
  if (!user) return "";
  return user.role === "admin" ? "Admin" : "Member";
}

function Avatar({ name }: { name: string | null | undefined }) {
  return (
    <span
      aria-hidden
      className="grid size-[26px] shrink-0 place-items-center rounded-full bg-surface-sunk text-[0.6875rem] font-[650] text-ink-2"
    >
      {initials(name)}
    </span>
  );
}

const ITEM_ICON = "size-4 text-ink-2";

export function UserMenu({ user, compact = false }: { user: User | null | undefined; compact?: boolean }) {
  const navigate = useNavigate();
  const logout = useLogout();
  const { openShortcuts } = useShell();
  const isAdmin = user?.role === "admin";

  const handleLogout = async () => {
    try {
      await logout.mutateAsync();
    } finally {
      // Even if the request failed (e.g. network), drop local state and go to /login.
      await navigate({ to: "/login" });
    }
  };

  const name = user ? user.name : "Account";
  const role = roleLabel(user);

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={`${name}${role ? `, ${role}` : ""}: account menu`}
        className={cn(
          "outline-none transition-colors duration-(--duration-fast) focus-visible:ring-2 focus-visible:ring-ring/50",
          compact
            ? "grid size-9 place-items-center rounded-full hover:bg-ink/[0.045]"
            : "flex h-10 w-full min-w-0 items-center gap-2.5 rounded-sm px-2 text-left hover:bg-ink/[0.045] data-[state=open]:bg-ink/[0.045]",
        )}
      >
        <Avatar name={user?.name} />
        {!compact && (
          <>
            <span className="flex min-w-0 flex-col">
              <span className="truncate text-[0.8125rem] leading-4 font-[560] text-ink">{name}</span>
              {role !== "" && <span className="truncate text-[0.71875rem] leading-[14px] text-ink-2">{role}</span>}
            </span>
            <ChevronsUpDown aria-hidden className="ml-auto size-3.5 shrink-0 text-ink-3" />
          </>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side={compact ? "right" : "top"}
        align={compact ? "end" : "start"}
        sideOffset={6}
        className="w-[232px] rounded-lg p-1.5"
      >
        <DropdownMenuLabel className="flex flex-col gap-0.5 px-2 pt-2 pb-2.5">
          <span className="truncate text-[0.84375rem] font-semibold text-ink">{user ? user.name : "Signed out"}</span>
          {role !== "" && <span className="truncate text-xs font-normal text-ink-2">{role}</span>}
          {user?.email && <span className="truncate text-xs font-normal text-ink-2">{user.email}</span>}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => void navigate({ to: "/settings" })}>
          <UserRound aria-hidden className={ITEM_ICON} />
          Account
        </DropdownMenuItem>
        {isAdmin && (
          <DropdownMenuItem onSelect={() => void navigate({ to: "/settings", hash: "administration" })}>
            <Settings aria-hidden className={ITEM_ICON} />
            Settings and admin
          </DropdownMenuItem>
        )}
        <DropdownMenuItem onSelect={openShortcuts}>
          <Keyboard aria-hidden className={ITEM_ICON} />
          Keyboard shortcuts
          <DropdownMenuShortcut>?</DropdownMenuShortcut>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <AppearanceMenuGroup />
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => void handleLogout()} disabled={logout.isPending}>
          <LogOut aria-hidden className={ITEM_ICON} />
          {logout.isPending ? "Logging out…" : "Log out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Reads the session itself, for places that only need the menu. */
export function SessionUserMenu({ compact = false }: { compact?: boolean }) {
  const { data } = useSession();
  return <UserMenu user={data} compact={compact} />;
}
