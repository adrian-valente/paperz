/** Users (settings, "People", admin only): everyone with access, from `GET /api/v1/users`. */

import { useUsers } from "@/lib/auth";
import { formatDay, initials, roleLabel } from "@/routes/settings/settings-format";
import { PanelError, PanelList } from "@/routes/settings/settings-ui";

export function UsersSection() {
  const users = useUsers();

  if (users.isPending) {
    return <div role="status" aria-label="Loading users" className="h-14 rounded-sm bg-surface-2 motion-safe:animate-pulse" />;
  }
  if (users.isError) {
    return (
      <PanelError
        message={users.error instanceof Error ? users.error.message : "Could not load users."}
        onRetry={() => void users.refetch()}
      />
    );
  }
  return (
    <PanelList label="Users">
      {users.data.map((user) => (
        <li key={user.id} className="flex min-h-14 items-center gap-3 py-2">
          <span
            aria-hidden
            className="grid size-[30px] shrink-0 place-items-center rounded-full bg-surface-sunk text-[0.6875rem] font-[650] text-ink-2"
          >
            {initials(user.name)}
          </span>
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <span className="truncate text-[0.875rem] font-[560] text-ink">{user.name}</span>
            <span className="truncate text-xs text-ink-2">{user.email}</span>
          </div>
          <div className="flex shrink-0 flex-col items-end gap-0.5 text-xs text-ink-2 max-sm:hidden">
            <span className="font-[560] text-ink">{roleLabel(user.role)}</span>
            <span>joined {formatDay(user.created_at)}</span>
          </div>
          <span className="text-xs font-[560] text-ink sm:hidden">{roleLabel(user.role)}</span>
        </li>
      ))}
    </PanelList>
  );
}
