/**
 * Settings page (`/settings`): one column of disclosure rows, each with a one-line preview while
 * closed. "You": the account, personal API tokens (create / show-once / revoke) and the
 * appearance switch; "People" (admins): invites and users; then the Administration list
 * (`id="administration"`, the target of the admin pages' back link), the way into the admin
 * pages. The open rows are remembered (scope `settings`).
 */

import { Contrast, KeyRound, Mail, Moon, Sun, SunMoon, UserRound, UsersRound } from "lucide-react";
import type { ReactNode } from "react";

import { AdministrationList } from "@/components/layout/AdministrationList";
import { DisclosureGroup, DisclosureRow } from "@/components/primitives/disclosure-row";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { useInvites, useSession, useTokens, useUsers } from "@/lib/auth";
import { useTheme, type ThemePreference } from "@/lib/theme";
import { AccountSection } from "@/routes/settings/AccountSection";
import { ApiTokensSection } from "@/routes/settings/ApiTokensSection";
import { InvitesSection } from "@/routes/settings/InvitesSection";
import { accountPreview, invitesPreview, tokensPreview, usersPreview } from "@/routes/settings/settings-format";
import { AdminsOnlyTag } from "@/routes/settings/settings-ui";
import { UsersSection } from "@/routes/settings/UsersSection";

const SCOPE = "settings";

const THEME_OPTIONS = [
  { value: "light", label: "Light", icon: <Sun aria-hidden /> },
  { value: "dark", label: "Dark", icon: <Moon aria-hidden /> },
  { value: "auto", label: "Auto", icon: <Contrast aria-hidden /> },
] as const satisfies ReadonlyArray<{ value: ThemePreference; label: string; icon: ReactNode }>;

/** A query's preview: a quiet placeholder while loading, a short failure note. */
function preview<T>(query: { isPending: boolean; isError: boolean; data: T | undefined }, render: (data: T) => string): ReactNode {
  if (query.isPending) return "Loading…";
  if (query.isError || query.data === undefined) return <span className="text-danger">Could not load</span>;
  return render(query.data);
}

/** Light / Dark / Auto, the same preference as the user menu's Appearance. */
function AppearanceRow() {
  const { preference, resolved, setPreference } = useTheme();
  return (
    <div className="grid min-h-(--height-row) grid-cols-[1.25rem_minmax(0,8.25rem)_minmax(0,1fr)] items-center gap-x-3 bg-surface px-4 py-2 text-ink">
      <SunMoon aria-hidden className="size-4 text-ink-2" />
      <span className="truncate text-[0.90625rem] font-[560]">Appearance</span>
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <SegmentedControl aria-label="Appearance" value={preference} onValueChange={setPreference} options={THEME_OPTIONS} />
        {preference === "auto" && (
          <span className="text-xs text-ink-2">System: {resolved === "dark" ? "Dark" : "Light"}</span>
        )}
      </div>
    </div>
  );
}

function PeopleGroup() {
  const invites = useInvites();
  const users = useUsers();
  return (
    <DisclosureGroup
      label={
        <span className="flex items-center gap-2">
          People <AdminsOnlyTag />
        </span>
      }
    >
      <DisclosureRow
        id="invites"
        rememberScope={SCOPE}
        icon={<Mail />}
        title="Invites"
        preview={preview(invites, (data) => invitesPreview(data))}
        panelVariant="indented"
      >
        <InvitesSection />
      </DisclosureRow>
      <DisclosureRow
        id="users"
        rememberScope={SCOPE}
        icon={<UsersRound />}
        title="Users"
        preview={preview(users, (data) => usersPreview(data))}
      >
        <UsersSection />
      </DisclosureRow>
    </DisclosureGroup>
  );
}

export function SettingsPage() {
  const session = useSession();
  const user = session.data ?? null;
  const isAdmin = user?.role === "admin";
  const tokens = useTokens();

  return (
    <section className="mx-auto flex w-full max-w-(--width-column) flex-col pt-2 pb-10">
      <header>
        <h1 className="font-serif text-page font-semibold tracking-[-0.01em] text-ink">Settings</h1>
      </header>

      <DisclosureGroup label="You">
        <DisclosureRow
          id="account"
          rememberScope={SCOPE}
          icon={<UserRound />}
          title="Account"
          preview={user === null ? "Loading…" : accountPreview(user)}
        >
          {user === null ? (
            <div role="status" aria-label="Loading account" className="h-24 rounded-sm bg-surface-2 motion-safe:animate-pulse" />
          ) : (
            <AccountSection user={user} />
          )}
        </DisclosureRow>
        <DisclosureRow
          id="tokens"
          rememberScope={SCOPE}
          icon={<KeyRound />}
          title="API tokens"
          preview={preview(tokens, (data) => tokensPreview(data))}
        >
          <ApiTokensSection />
        </DisclosureRow>
        <AppearanceRow />
      </DisclosureGroup>

      {isAdmin && <PeopleGroup />}

      {isAdmin && (
        <div className="mt-7">
          <AdministrationList />
        </div>
      )}
    </section>
  );
}
