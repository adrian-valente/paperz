/** Account overview tab: who is signed in. */

import type { User } from "@/lib/auth-api";
import { formatDateTime } from "@/lib/format";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function AccountSection({ user }: { user: User | null }) {
  if (user === null) {
    return <p className="text-sm text-muted-foreground">Loading account…</p>;
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Account</CardTitle>
        <CardDescription>Signed in with the session cookie set at login.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 text-sm">
        <div className="flex items-center gap-2">
          <span className="font-medium">{user.name}</span>
          <Badge variant={user.role === "admin" ? "default" : "secondary"}>{user.role}</Badge>
        </div>
        <p className="text-muted-foreground">{user.email}</p>
        <p className="text-xs text-muted-foreground">
          Member since {formatDateTime(user.created_at)}
        </p>
      </CardContent>
    </Card>
  );
}
