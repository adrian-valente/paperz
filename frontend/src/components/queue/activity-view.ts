/**
 * Activity's two views (sprint 5 S2): the queue (`/queue`) and, for admins, the usage
 * (`/queue?view=usage`). The `/queue` route has no `validateSearch` in the frozen route table, so
 * the param is read loosely and written through `navigate` / `Link` with this search object; the
 * default view leaves the URL clean.
 */

export type ActivityView = "queue" | "usage";

/** The search params of the Usage view: `Link to="/queue" search={USAGE_VIEW_SEARCH}`. */
export const USAGE_VIEW_SEARCH: Readonly<Record<string, string>> = { view: "usage" };

/** The view a `/queue` URL asks for; members only ever get the queue. */
export function activityView(search: Record<string, unknown>, isAdmin: boolean): ActivityView {
  return isAdmin && search.view === "usage" ? "usage" : "queue";
}

/** The search params of `view` (none for the default queue view). */
export function activityViewSearch(view: ActivityView): Record<string, string> {
  return view === "usage" ? { ...USAGE_VIEW_SEARCH } : {};
}
