/**
 * Invites (settings, "People", admin only). Creates invite links (`POST /auth/invites`), shows
 * the full link once, and lists existing invites with revoke (after a confirmation). The link
 * points at `/invite/{token}`, which the accept-invite page consumes.
 */

import { useState, type FormEvent } from "react";

import type { CreatedInvite, Invite, UserRole } from "@/api/auth-api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useCreateInvite, useInvites, useRevokeInvite } from "@/lib/auth";
import { inviteUrl } from "@/lib/urls";
import { cn } from "@/lib/utils";
import { formatDay, inviteExpired, relativeTime, roleLabel } from "@/routes/settings/settings-format";
import { ConfirmDialog, PanelError, PanelList, PanelNote, ShowOnceCallout } from "@/routes/settings/settings-ui";

function InviteRow({ invite, onRevoke }: { invite: Invite; onRevoke: () => void }) {
  const expired = inviteExpired(invite);
  return (
    <li className="flex min-h-14 items-center gap-3 py-2">
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="truncate text-[0.875rem] font-[560] text-ink">{invite.email}</span>
        <span className="truncate text-xs text-ink-2">
          {roleLabel(invite.role)} ·{" "}
          <span className={cn(expired && "text-amber-ink")}>
            {expired ? "expired" : "expires"} {relativeTime(invite.expires_at)}
          </span>{" "}
          · created {formatDay(invite.created_at)}
        </span>
      </div>
      <Button type="button" variant="outline" size="sm" className="h-7" onClick={onRevoke}>
        Revoke
      </Button>
    </li>
  );
}

export function InvitesSection() {
  const invites = useInvites();
  const createInvite = useCreateInvite();
  const revokeInvite = useRevokeInvite();

  const [email, setEmail] = useState("");
  const [role, setRole] = useState<UserRole>("member");
  const [created, setCreated] = useState<CreatedInvite | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<Invite | null>(null);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const onCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setCreateError(null);
    try {
      const invite = await createInvite.mutateAsync({ email: email.trim(), role });
      setCreated(invite);
      setEmail("");
    } catch (cause) {
      setCreateError(cause instanceof Error ? cause.message : "Could not create the invite.");
    }
  };

  const onRevoke = async () => {
    if (revoking === null) return;
    setRevokeError(null);
    try {
      await revokeInvite.mutateAsync(revoking.id);
      if (created?.id === revoking.id) setCreated(null);
      setRevoking(null);
    } catch (cause) {
      setRevokeError(cause instanceof Error ? cause.message : "Could not revoke the invite.");
    }
  };

  const list = invites.data ?? [];

  return (
    <div className="flex flex-col gap-4">
      <PanelNote>New accounts can only be created through an invite link once an admin exists.</PanelNote>

      <form onSubmit={onCreate} className="flex flex-wrap items-start gap-x-2 gap-y-3">
        <div className="flex min-w-56 flex-1 flex-col gap-1.5">
          <Label htmlFor="invite-email">Email</Label>
          <Input
            id="invite-email"
            type="email"
            required
            placeholder="teammate@example.org"
            value={email}
            className="h-8"
            aria-invalid={createError !== null ? true : undefined}
            aria-describedby={createError !== null ? "invite-email-error" : undefined}
            onChange={(event) => setEmail(event.target.value)}
          />
          {createError !== null && (
            <p id="invite-email-error" role="alert" className="text-[0.8125rem] text-danger">
              {createError}
            </p>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="invite-role">Role</Label>
          <Select value={role} onValueChange={(value) => setRole(value as UserRole)}>
            <SelectTrigger id="invite-role" size="sm" className="w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="member">member</SelectItem>
              <SelectItem value="admin">admin</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <Button type="submit" size="sm" className="mt-[1.375rem]" disabled={createInvite.isPending}>
          {createInvite.isPending ? "Creating…" : "Create invite"}
        </Button>
      </form>

      {created !== null && (
        <ShowOnceCallout
          title={`Invite link for ${created.email}`}
          note={`Expires ${formatDay(created.expires_at)}. Send this link: it is only shown now; the list keeps the email.`}
          value={inviteUrl(created.token)}
          valueLabel="Invite link"
        />
      )}

      {invites.isPending ? (
        <div role="status" aria-label="Loading invites" className="h-14 rounded-sm bg-surface-2 motion-safe:animate-pulse" />
      ) : invites.isError ? (
        <PanelError
          message={invites.error instanceof Error ? invites.error.message : "Could not load invites."}
          onRetry={() => void invites.refetch()}
        />
      ) : list.length === 0 ? (
        <PanelNote className="text-ink">No invites yet.</PanelNote>
      ) : (
        <PanelList label="Invites">
          {list.map((invite) => (
            <InviteRow
              key={invite.id}
              invite={invite}
              onRevoke={() => {
                setRevokeError(null);
                setRevoking(invite);
              }}
            />
          ))}
        </PanelList>
      )}

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => {
          if (!open) setRevoking(null);
        }}
        title={`Revoke the invite for ${revoking?.email ?? ""}?`}
        description="The link stops working at once. You can create a new invite at any time."
        confirmLabel="Revoke invite"
        pending={revokeInvite.isPending}
        error={revokeError}
        onConfirm={() => void onRevoke()}
      />
    </div>
  );
}
