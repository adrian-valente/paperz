/**
 * Invites tab (admin only). Creates invite links (`POST /auth/invites`), shows the full link
 * once, and lists existing invites with revoke. The link points at `/invite/{token}`, which the
 * accept-invite page consumes.
 */

import { useState, type FormEvent } from "react";

import type { CreatedInvite, UserRole } from "@/api/auth-api";
import { useCreateInvite, useInvites, useRevokeInvite } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { inviteUrl } from "@/lib/urls";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export function InvitesSection() {
  const invites = useInvites();
  const createInvite = useCreateInvite();
  const revokeInvite = useRevokeInvite();

  const [email, setEmail] = useState("");
  const [role, setRole] = useState<UserRole>("member");
  const [created, setCreated] = useState<CreatedInvite | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    try {
      const invite = await createInvite.mutateAsync({ email: email.trim(), role });
      setCreated(invite);
      setEmail("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not create the invite.");
    }
  };

  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      // Clipboard may be unavailable; the link stays selectable.
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Invites</CardTitle>
        <CardDescription>
          New accounts can only be created through an invite link once an admin exists.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <form onSubmit={onCreate} className="flex flex-wrap items-end gap-4">
          <div className="flex min-w-56 flex-1 flex-col gap-2">
            <Label htmlFor="invite-email">Email</Label>
            <Input
              id="invite-email"
              type="email"
              required
              placeholder="teammate@example.org"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="invite-role">Role</Label>
            <Select value={role} onValueChange={(value) => setRole(value as UserRole)}>
              <SelectTrigger id="invite-role" className="w-36">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="member">member</SelectItem>
                <SelectItem value="admin">admin</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <Button type="submit" disabled={createInvite.isPending}>
            {createInvite.isPending ? "Creating…" : "Create invite"}
          </Button>
        </form>
        {error !== null && (
          <Alert variant="destructive">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}
        {created !== null && (
          <Alert>
            <AlertTitle>Invite link for {created.email}</AlertTitle>
            <AlertDescription className="flex flex-col gap-2">
              <span className="text-xs text-muted-foreground">
                Expires {formatDateTime(created.expires_at)}. Send this link — it is only listed here
                by token prefix.
              </span>
              <div className="flex items-center gap-2">
                <Input readOnly value={inviteUrl(created.token)} className="font-mono text-xs" onFocus={(e) => e.target.select()} />
                <Button type="button" variant="outline" size="sm" onClick={() => void copy(inviteUrl(created.token))}>
                  Copy
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}
        {invites.isPending ? (
          <Skeleton className="h-24 w-full" />
        ) : invites.isError ? (
          <Alert variant="destructive">
            <AlertDescription>
              {invites.error instanceof Error ? invites.error.message : "Could not load invites."}
            </AlertDescription>
          </Alert>
        ) : (invites.data ?? []).length === 0 ? (
          <p className="text-sm text-muted-foreground">No invites yet.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Email</TableHead>
                <TableHead>Role</TableHead>
                <TableHead>Expires</TableHead>
                <TableHead>Created</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(invites.data ?? []).map((invite) => (
                <TableRow key={invite.id}>
                  <TableCell className="font-medium">{invite.email}</TableCell>
                  <TableCell>
                    <Badge variant={invite.role === "admin" ? "default" : "secondary"}>{invite.role}</Badge>
                  </TableCell>
                  <TableCell>{formatDateTime(invite.expires_at)}</TableCell>
                  <TableCell>{formatDateTime(invite.created_at)}</TableCell>
                  <TableCell className="text-right">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={revokeInvite.isPending}
                      onClick={() => void revokeInvite.mutateAsync(invite.id)}
                    >
                      Revoke
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
