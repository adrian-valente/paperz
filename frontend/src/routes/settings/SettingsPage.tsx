/**
 * Settings page (`/settings`): account overview, personal API tokens (create / show-once /
 * revoke), and — for admins — invite management, the user list and the Administration list
 * (sprint 5 A10: the way into the admin pages, which left the sidebar).
 */

import { AdministrationList } from "@/components/layout/AdministrationList";
import { useSession } from "@/lib/auth";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AccountSection } from "@/routes/settings/AccountSection";
import { ApiTokensSection } from "@/routes/settings/ApiTokensSection";
import { InvitesSection } from "@/routes/settings/InvitesSection";
import { UsersSection } from "@/routes/settings/UsersSection";

export function SettingsPage() {
  const { data: user } = useSession();
  const isAdmin = user?.role === "admin";

  return (
    <section className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Settings</h1>
        <p className="text-sm text-muted-foreground">
          Your account, personal API tokens, and — for admins — invites and users.
        </p>
      </div>
      <Tabs defaultValue="account">
        <TabsList>
          <TabsTrigger value="account">Account</TabsTrigger>
          <TabsTrigger value="tokens">API tokens</TabsTrigger>
          {isAdmin && <TabsTrigger value="invites">Invites</TabsTrigger>}
          {isAdmin && <TabsTrigger value="users">Users</TabsTrigger>}
        </TabsList>
        <TabsContent value="account" className="mt-4">
          <AccountSection user={user ?? null} />
        </TabsContent>
        <TabsContent value="tokens" className="mt-4">
          <ApiTokensSection />
        </TabsContent>
        {isAdmin && (
          <TabsContent value="invites" className="mt-4">
            <InvitesSection />
          </TabsContent>
        )}
        {isAdmin && (
          <TabsContent value="users" className="mt-4">
            <UsersSection />
          </TabsContent>
        )}
      </Tabs>
      {isAdmin && <AdministrationList />}
    </section>
  );
}
