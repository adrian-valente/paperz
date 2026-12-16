/**
 * The base fixture set every shot starts from (signed in as the admin, idle queue). A route in
 * `routes.ts` can put its own handlers in front of these (`fixtures: [...]`): the first route
 * that matches a request answers it.
 *
 * Adding an area: create `fixtures/<area>.ts` exporting `routes: FixtureRoute[]` (and any
 * overrides), then add it below.
 */

import type { FixtureRoute } from "../lib/fixture.ts";
import { routes as admin } from "./admin.ts";
import { routes as auth } from "./auth.ts";
import { routes as chat } from "./chat.ts";
import { routes as graph } from "./graph.ts";
import { routes as labels } from "./labels.ts";
import { routes as library } from "./library.ts";
import { routes as papers } from "./papers.ts";
import { routes as queue } from "./queue.ts";
import { routes as reader } from "./reader.ts";
import { routes as search } from "./search.ts";

export const BASE_FIXTURES: readonly FixtureRoute[] = [
  ...auth,
  ...library,
  ...papers,
  ...labels,
  ...queue,
  ...search,
  ...graph,
  ...reader,
  ...admin,
  ...chat,
];
