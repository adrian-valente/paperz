/**
 * The live-events stream for screenshots. Vite proxies `/api/*` to `PAPERZ_API_URL`; the harness
 * points that at this tiny server, which keeps `GET /api/v1/events` open and idle (a comment every
 * 15 s), so the app sees a connected stream and never reconnects. A route's scripted events
 * arrive in the `x-shots-events` request header (set by the harness) and are sent after their
 * delays.
 */

import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";

export interface ScriptedEvent {
  /** Milliseconds after the stream opens. */
  afterMs: number;
  /** The event type, e.g. `queue.item` (see src/lib/events.ts). */
  type: string;
  /** The full event object (its `type` included), sent as JSON. */
  data: unknown;
}

export const EVENTS_HEADER = "x-shots-events";

export async function startEventServer(): Promise<{ server: Server; url: string }> {
  const server = createServer((request, response) => {
    if (request.url?.split("?")[0] !== "/api/v1/events") {
      response.writeHead(404, { "content-type": "application/json" });
      response.end(JSON.stringify({ detail: "Only /api/v1/events is served here; fixtures answer the rest." }));
      return;
    }
    response.writeHead(200, {
      "content-type": "text/event-stream",
      "cache-control": "no-cache",
      connection: "keep-alive",
    });
    response.write("retry: 600000\n: paperz screenshot harness, idle stream\n\n");
    const timers: NodeJS.Timeout[] = [setInterval(() => response.write(": idle\n\n"), 15_000)];
    const header = request.headers[EVENTS_HEADER];
    const script: ScriptedEvent[] = typeof header === "string" ? (JSON.parse(header) as ScriptedEvent[]) : [];
    for (const event of script) {
      timers.push(
        setTimeout(() => response.write(`event: ${event.type}\ndata: ${JSON.stringify(event.data)}\n\n`), event.afterMs),
      );
    }
    request.on("close", () => timers.forEach((timer) => clearTimeout(timer)));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return { server, url: `http://127.0.0.1:${port}` };
}
