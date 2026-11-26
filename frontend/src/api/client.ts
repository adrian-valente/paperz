/**
 * Typed API client generated from backend/openapi.json (`make openapi`).
 * Never hand-write request/response types: regenerate instead (planning/2026-11-26-sprint.md).
 */
import createClient from "openapi-fetch";

import type { paths } from "./schema";

export const api = createClient<paths>({ baseUrl: "", credentials: "same-origin" });

export type { components, paths } from "./schema";
