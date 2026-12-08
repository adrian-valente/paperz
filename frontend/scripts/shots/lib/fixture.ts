/**
 * Fixture routes for the screenshot harness: `/api/v1/*` handlers typed against the generated API
 * contract (`src/api/schema.d.ts`), so a schema change that breaks a fixture fails the typecheck
 * (`pnpm exec tsc -p scripts/shots`). No Playwright or Node imports here: fixture modules are
 * plain data and functions.
 *
 *   get("/api/v1/papers/{paper_id}", ({ params }) => PAPERS.get(params.paper_id) ?? reply.status(404))
 *
 * A handler returns the response body (typed by the path's 200/201 schema) or a `Reply` for
 * another status, an empty body or non-JSON content. Returning `undefined` passes the request on
 * to the next matching route (e.g. a generic handler after a specific one).
 */

import type { paths } from "../../../src/api/schema.d.ts";

export type Method = "get" | "post" | "put" | "patch" | "delete";

/** The `{name}` segments of a path pattern: `"/papers/{paper_id}"` → `"paper_id"`. */
export type ParamNames<P extends string> = P extends `${string}{${infer Name}}${infer Rest}`
  ? Name | ParamNames<Rest>
  : never;

export interface FixtureRequest<P extends string = string> {
  method: Method;
  /** Path without the query, e.g. `/api/v1/papers/123`. */
  path: string;
  /** Values of the `{name}` segments of the matched pattern. */
  params: Record<ParamNames<P>, string>;
  query: URLSearchParams;
  /** Parsed JSON body, or the raw text, or `null`. */
  body: unknown;
}

/** A response other than a plain 200 JSON body. */
export class Reply {
  readonly status: number;
  readonly json: unknown;
  readonly text: string | undefined;
  readonly contentType: string;

  constructor(status: number, options: { json?: unknown; text?: string; contentType?: string } = {}) {
    this.status = status;
    this.json = options.json;
    this.text = options.text;
    this.contentType = options.contentType ?? "application/json";
  }
}

export const reply = {
  /** JSON with an explicit status. */
  json: (status: number, json: unknown): Reply => new Reply(status, { json }),
  /** An error with FastAPI's `{ detail }` body. */
  status: (status: number, detail = "Not found in the screenshot fixtures"): Reply =>
    new Reply(status, { json: { detail } }),
  noContent: (): Reply => new Reply(204),
  /** Raw content (a PDF, an image, text). */
  raw: (text: string, contentType: string, status = 200): Reply => new Reply(status, { text, contentType }),
};

type ApiPath = keyof paths;

/** Paths of the contract that define `method`. */
export type PathWith<M extends Method> = {
  [P in ApiPath]: paths[P] extends { [K in M]: { responses: unknown } } ? P : never;
}[ApiPath];

type JsonContent<R> = R extends { content: { "application/json": infer T } } ? T : never;

/** The JSON body of the operation's success response (200, else 201). */
export type SuccessBody<Op> = Op extends { responses: infer R }
  ? R extends { 200: infer S }
    ? JsonContent<S>
    : R extends { 201: infer S }
      ? JsonContent<S>
      : never
  : never;

export type Handler<M extends Method, P extends PathWith<M>> = (
  request: FixtureRequest<P>,
) => SuccessBody<paths[P][M]> | Reply | undefined;

export interface FixtureRoute {
  method: Method;
  pattern: string;
  /** `null` when the path does not match, else the `{name}` parameters. */
  match: (path: string) => Record<string, string> | null;
  handle: (request: FixtureRequest & { params: Record<string, string> }) => unknown;
}

function compile(pattern: string): (path: string) => Record<string, string> | null {
  const names: string[] = [];
  const source = pattern
    .split("/")
    .map((segment) => {
      const name = /^\{(.+)\}$/.exec(segment)?.[1];
      if (name === undefined) return segment.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      names.push(name);
      return "([^/]+)";
    })
    .join("/");
  const regex = new RegExp(`^${source}/?$`);
  return (path) => {
    const found = regex.exec(path);
    if (found === null) return null;
    return Object.fromEntries(names.map((name, index) => [name, decodeURIComponent(found[index + 1] ?? "")]));
  };
}

export function route<M extends Method, P extends PathWith<M>>(method: M, path: P, handle: Handler<M, P>): FixtureRoute {
  return { method, pattern: path, match: compile(path), handle: handle as unknown as FixtureRoute["handle"] };
}

export const get = <P extends PathWith<"get">>(path: P, handle: Handler<"get", P>) => route("get", path, handle);
export const post = <P extends PathWith<"post">>(path: P, handle: Handler<"post", P>) => route("post", path, handle);
export const put = <P extends PathWith<"put">>(path: P, handle: Handler<"put", P>) => route("put", path, handle);
export const patch = <P extends PathWith<"patch">>(path: P, handle: Handler<"patch", P>) =>
  route("patch", path, handle);
export const del = <P extends PathWith<"delete">>(path: P, handle: Handler<"delete", P>) =>
  route("delete", path, handle);

/**
 * An endpoint the contract does not have yet (another task's backend in flight). Switch to
 * `get`/`post`… once `make openapi` brings it into `schema.d.ts`, so the typecheck covers it.
 */
export function untyped(
  method: Method,
  pattern: `/api/v1/${string}`,
  handle: (request: FixtureRequest) => unknown,
): FixtureRoute {
  return { method, pattern, match: compile(pattern), handle };
}

/** Finds the first route answering the request: its handler's result as a `Reply`. */
export function resolve(routes: readonly FixtureRoute[], request: Omit<FixtureRequest, "params">): Reply | null {
  for (const candidate of routes) {
    if (candidate.method !== request.method) continue;
    const params = candidate.match(request.path);
    if (params === null) continue;
    const result = candidate.handle({ ...request, params });
    if (result === undefined) continue;
    return result instanceof Reply ? result : new Reply(200, { json: result });
  }
  return null;
}

/** Deterministic UUIDs: `uuid(1, 7)` → `00000001-0000-4000-8000-000000000007`. */
export function uuid(group: number, index: number): string {
  return `${group.toString(16).padStart(8, "0")}-0000-4000-8000-${index.toString(16).padStart(12, "0")}`;
}

/** The fixed "now" of every screenshot (the browser clock is frozen to it). */
export const NOW = "2026-12-07T10:30:00Z";

/** An ISO date `days` before `NOW` (fractional days allowed). */
export function daysAgo(days: number): string {
  return new Date(Date.parse(NOW) - days * 86_400_000).toISOString();
}
