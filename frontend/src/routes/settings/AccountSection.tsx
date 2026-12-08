/** Account (settings, "You"): who is signed in. The row's preview is `accountPreview`. */

import type { User } from "@/api/auth-api";
import { formatDay, roleLabel } from "@/routes/settings/settings-format";
import { PanelNote } from "@/routes/settings/settings-ui";

export function AccountSection({ user }: { user: User }) {
  return (
    <div className="flex flex-col gap-3">
      <dl className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 text-[0.84375rem] max-sm:grid-cols-1 max-sm:gap-y-0.5">
        <dt className="text-ink-2">Name</dt>
        <dd className="truncate text-ink max-sm:mb-2">{user.name}</dd>
        <dt className="text-ink-2">Email</dt>
        <dd className="truncate text-ink max-sm:mb-2">{user.email}</dd>
        <dt className="text-ink-2">Role</dt>
        <dd className="text-ink max-sm:mb-2">{roleLabel(user.role)}</dd>
        <dt className="text-ink-2">Member since</dt>
        <dd className="text-ink">{formatDay(user.created_at)}</dd>
      </dl>
      <PanelNote>Signed in with the session cookie set at login.</PanelNote>
    </div>
  );
}
