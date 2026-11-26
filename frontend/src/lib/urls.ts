/** URL builders for frontend routes (the route table itself is frozen in `src/router.tsx`). */

/** Absolute invite link for a token, as shown to the admin right after creation. */
export function inviteUrl(token: string): string {
  return `${window.location.origin}/invite/${token}`;
}
