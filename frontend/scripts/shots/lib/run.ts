/**
 * The screenshot run: starts the idle SSE server and Vite on the given port, opens Chromium
 * (Playwright, from frontend/node_modules), answers every `/api/v1/*` request from the fixtures,
 * shoots each route × theme × width, then stops everything. Returns the process exit code:
 * 0 when every shot is clean, 1 when any shot logged a console error, a page error, an unmocked
 * request or failed to load, 2 for usage errors.
 */

import { spawn, type ChildProcess } from "node:child_process";
import { mkdirSync } from "node:fs";
import { createServer } from "node:net";
import { dirname, join, resolve as resolvePath } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

import { chromium, type Browser, type BrowserContext, type Page, type Request } from "@playwright/test";

import { BASE_FIXTURES } from "../fixtures/index.ts";
import { ROUTES, type ShotRoute } from "../routes.ts";
import { NOW, resolve, type FixtureRoute, type Method } from "./fixture.ts";
import { EVENTS_HEADER, startEventServer } from "./sse.ts";

const FRONTEND = resolvePath(dirname(fileURLToPath(import.meta.url)), "../../..");
const RESERVED_PORTS = new Set([5173, 8080, 8000, 18080]);
const THEME_STORAGE_KEY = "paperz.theme";

const USAGE = `usage: node frontend/scripts/shots/shoot.mjs --port <port> [--out <dir>] [--routes a,b]
         [--themes light,dark] [--widths 1440,760] [--height 900] [--scale 1] [--list]

  --port     free port for the Vite dev server (not 5173, 8000, 8080, 18080)
  --out      output directory (default /tmp/paperz-shots)
  --routes   route names from scripts/shots/routes.ts (default: all but opt-in ones)
  --themes   light, dark (default both)
  --widths   viewport widths in px (default 1440,760)
  --height   viewport height in px (default 900)
  --scale    device scale factor (default 1; 2 for retina detail)
  --list     print the routes and exit`;

interface Options {
  port: number;
  out: string;
  routes: ShotRoute[];
  themes: Array<"light" | "dark">;
  widths: number[];
  height: number;
  scale: number;
}

interface ShotResult {
  file: string;
  problems: string[];
}

function parseOptions(argv: string[]): Options | string {
  const { values } = parseArgs({
    args: argv,
    options: {
      port: { type: "string" },
      out: { type: "string", default: "/tmp/paperz-shots" },
      routes: { type: "string" },
      themes: { type: "string", default: "light,dark" },
      widths: { type: "string", default: "1440,760" },
      height: { type: "string", default: "900" },
      scale: { type: "string", default: "1" },
      list: { type: "boolean", default: false },
      help: { type: "boolean", default: false },
    },
  });
  if (values.help) return USAGE;
  if (values.list) {
    return ROUTES.map((route) => `${route.name.padEnd(20)} ${route.path}${route.optIn ? "  (opt-in)" : ""}\n${" ".repeat(21)}${route.description}`).join("\n");
  }
  const port = Number(values.port);
  if (!Number.isInteger(port) || port <= 1024) return `--port is required (a free port above 1024)\n\n${USAGE}`;
  if (RESERVED_PORTS.has(port)) return `port ${port} is reserved (dev server / live stack); pick another`;
  const names = values.routes?.split(",").map((name) => name.trim()).filter(Boolean);
  const routes = names === undefined ? ROUTES.filter((route) => !route.optIn) : names.map((name) => ROUTES.find((route) => route.name === name));
  const unknown = names?.filter((_, index) => routes[index] === undefined) ?? [];
  if (unknown.length > 0) return `unknown route(s): ${unknown.join(", ")} (see --list)`;
  const themes = values.themes.split(",").map((theme) => theme.trim());
  if (themes.some((theme) => theme !== "light" && theme !== "dark")) return "--themes takes light and/or dark";
  const widths = values.widths.split(",").map(Number);
  if (widths.some((width) => !Number.isInteger(width) || width < 320)) return "--widths takes integers ≥ 320";
  return {
    port,
    out: resolvePath(values.out),
    routes: routes as ShotRoute[],
    themes: themes as Array<"light" | "dark">,
    widths,
    height: Number(values.height),
    scale: Number(values.scale),
  };
}

async function portIsFree(port: number): Promise<boolean> {
  return new Promise((resolveFree) => {
    const probe = createServer();
    probe.once("error", () => resolveFree(false));
    probe.listen(port, "127.0.0.1", () => probe.close(() => resolveFree(true)));
  });
}

async function startVite(port: number, apiUrl: string): Promise<ChildProcess> {
  const vite = spawn(join(FRONTEND, "node_modules/.bin/vite"), ["--port", String(port), "--strictPort", "--host", "127.0.0.1"], {
    cwd: FRONTEND,
    env: { ...process.env, PAPERZ_API_URL: apiUrl, BROWSER: "none", FORCE_COLOR: "0" },
    stdio: ["ignore", "pipe", "pipe"],
    detached: true,
  });
  let log = "";
  vite.stdout?.on("data", (chunk: Buffer) => (log += chunk.toString()));
  vite.stderr?.on("data", (chunk: Buffer) => (log += chunk.toString()));
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    if (vite.exitCode !== null) throw new Error(`vite exited (${vite.exitCode}):\n${log}`);
    try {
      const response = await fetch(`http://127.0.0.1:${port}/`);
      if (response.ok) return vite;
    } catch {
      // not listening yet
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, 250));
  }
  stopProcess(vite);
  throw new Error(`vite did not start on :${port} within 60 s:\n${log}`);
}

function stopProcess(child: ChildProcess): void {
  if (child.pid === undefined || child.exitCode !== null) return;
  try {
    process.kill(-child.pid, "SIGTERM"); // the whole group (vite and its esbuild/rolldown workers)
  } catch {
    child.kill("SIGTERM");
  }
}

/** Answers `/api/v1/*` from the fixtures; counts requests in flight for `settle`. */
async function wireApi(page: Page, route: ShotRoute, problems: string[], inFlight: Set<Request>): Promise<void> {
  const fixtures: readonly FixtureRoute[] = [...(route.fixtures ?? []), ...BASE_FIXTURES];
  const events = JSON.stringify(route.events ?? []);
  await page.route("**/api/v1/**", async (intercepted) => {
    const request = intercepted.request();
    const url = new URL(request.url());
    if (url.pathname === "/api/v1/events") {
      // Through Vite's proxy to the idle SSE server (scripted events in a header).
      await intercepted.continue({ headers: { ...request.headers(), [EVENTS_HEADER]: events } });
      return;
    }
    inFlight.add(request);
    try {
      const raw = request.postData();
      let body: unknown = raw;
      try {
        body = raw === null ? null : JSON.parse(raw);
      } catch {
        // keep the raw text
      }
      const answer = resolve(fixtures, {
        method: request.method().toLowerCase() as Method,
        path: url.pathname,
        query: url.searchParams,
        body,
      });
      if (answer === null) {
        problems.push(`unmocked request: ${request.method()} ${url.pathname}${url.search}`);
        await intercepted.fulfill({ status: 404, contentType: "application/json", body: '{"detail":"No fixture"}' });
        return;
      }
      await intercepted.fulfill({
        status: answer.status,
        contentType: answer.contentType,
        body: answer.text ?? (answer.json === undefined ? "" : JSON.stringify(answer.json)),
      });
    } finally {
      inFlight.delete(request);
    }
  });
}

/** Ready selector, then no fixture request in flight for 300 ms, fonts loaded, two frames. */
async function settle(page: Page, inFlight: Set<Request>, ready: string | undefined): Promise<void> {
  if (ready !== undefined) await page.locator(ready).first().waitFor({ state: "visible", timeout: 20_000 });
  const deadline = Date.now() + 10_000;
  let quietSince = Date.now();
  while (Date.now() < deadline) {
    if (inFlight.size > 0) quietSince = Date.now();
    else if (Date.now() - quietSince >= 300) break;
    await page.waitForTimeout(50);
  }
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
  });
}

async function shoot(
  context: BrowserContext,
  options: Options,
  route: ShotRoute,
  theme: "light" | "dark",
  width: number,
): Promise<ShotResult> {
  const file = join(options.out, `${route.name}-${theme}-${width}.png`);
  const problems: string[] = [];
  const inFlight = new Set<Request>();
  const page = await context.newPage();
  await page.setViewportSize({ width, height: options.height });
  await page.clock.setFixedTime(new Date(NOW));
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    if ((route.expectedConsoleErrors ?? []).some((pattern) => pattern.test(text))) return;
    problems.push(`console error: ${text}`);
  });
  page.on("pageerror", (error) => problems.push(`page error: ${error.message}`));
  page.on("requestfailed", (request) => {
    const failure = request.failure()?.errorText ?? "";
    // The SSE stream is aborted when the page closes; that is not a problem.
    if (!request.url().endsWith("/api/v1/events") && !failure.includes("ERR_ABORTED")) {
      problems.push(`request failed: ${request.method()} ${request.url()} (${failure})`);
    }
  });
  await wireApi(page, route, problems, inFlight);
  try {
    await page.goto(`http://127.0.0.1:${options.port}${route.path}`, { waitUntil: "domcontentloaded" });
    await settle(page, inFlight, route.ready ?? "css=h1");
    for (const action of route.actions ?? []) {
      await action(page);
      await settle(page, inFlight, undefined);
    }
    await page.screenshot({ path: file, fullPage: route.fullPage ?? false, animations: "disabled", caret: "hide" });
  } catch (error) {
    problems.push(`shot failed: ${error instanceof Error ? error.message.split("\n")[0] : String(error)}`);
    await page.screenshot({ path: file, animations: "disabled" }).catch(() => undefined);
  } finally {
    await page.close();
  }
  return { file, problems };
}

export async function main(argv: string[]): Promise<number> {
  const options = parseOptions(argv);
  if (typeof options === "string") {
    const isList = argv.includes("--list") || argv.includes("--help");
    (isList ? console.log : console.error)(options);
    return isList ? 0 : 2;
  }
  if (!(await portIsFree(options.port))) {
    console.error(`port ${options.port} is in use; pick a free one`);
    return 2;
  }
  mkdirSync(options.out, { recursive: true });

  const events = await startEventServer();
  let vite: ChildProcess | null = null;
  let browser: Browser | null = null;
  const stop = (): void => {
    if (vite !== null) stopProcess(vite);
    events.server.close();
  };
  process.once("SIGINT", () => {
    stop();
    process.exit(130);
  });

  const results: ShotResult[] = [];
  try {
    console.log(`starting vite on :${options.port} …`);
    vite = await startVite(options.port, events.url);
    browser = await chromium.launch();
    for (const theme of options.themes) {
      const context = await browser.newContext({
        colorScheme: theme,
        reducedMotion: "reduce",
        deviceScaleFactor: options.scale,
        locale: "en-GB",
        timezoneId: "Europe/Paris",
      });
      await context.addInitScript(
        ([key, value]) => {
          try {
            window.localStorage.setItem(key, value);
          } catch {
            // storage unavailable: the emulated color scheme (Auto) still applies
          }
        },
        [THEME_STORAGE_KEY, theme] as const,
      );
      for (const route of options.routes) {
        for (const width of options.widths) {
          const result = await shoot(context, options, route, theme, width);
          results.push(result);
          console.log(`${result.problems.length === 0 ? "ok  " : "FAIL"} ${result.file}`);
          for (const problem of result.problems) console.log(`       ${problem}`);
        }
      }
      await context.close();
    }
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    return 1;
  } finally {
    await browser?.close();
    stop();
  }
  const failed = results.filter((result) => result.problems.length > 0);
  console.log(`\n${results.length - failed.length}/${results.length} clean shots in ${options.out}`);
  return failed.length === 0 ? 0 : 1;
}
