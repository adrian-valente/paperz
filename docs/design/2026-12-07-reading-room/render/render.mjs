// Renders the static slide HTML files of the redesign decks to PNG with Playwright's Chromium.
//
//   node docs/design/2026-12-07-reading-room/render/render.mjs <dir-or-html> [more…]
//        [--only=05] [--clip=x,y,w,h --out=/tmp/crop.png]
//
// A directory renders every `NN-*.html` file in it; each PNG is written next to its HTML with the
// same name. Slides are 1600x1000 CSS px at deviceScaleFactor 2. After each render the script
// reports layout problems: the page scrolling past the slide, and nowrap text overflowing its box
// (elements marked `data-allow-overflow` are skipped).
import { readdirSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "../../../..");
const require = createRequire(join(repoRoot, "frontend/package.json"));
const { chromium } = require("@playwright/test");

const WIDTH = 1600;
const HEIGHT = 1000;

const args = process.argv.slice(2);
const flags = Object.fromEntries(
  args.filter((a) => a.startsWith("--")).map((a) => {
    const [k, v] = a.slice(2).split("=");
    return [k, v ?? "true"];
  }),
);
const targets = args.filter((a) => !a.startsWith("--"));
if (targets.length === 0) {
  console.error("usage: render.mjs <dir-or-html> [...] [--only=NN] [--clip=x,y,w,h --out=file]");
  process.exit(2);
}

const files = [];
for (const t of targets) {
  const p = resolve(t);
  if (statSync(p).isDirectory()) {
    for (const f of readdirSync(p).sort()) {
      if (/^\d\d-.*\.html$/.test(f)) files.push(join(p, f));
    }
  } else {
    files.push(p);
  }
}
const selected = flags.only
  ? files.filter((f) => flags.only.split(",").some((n) => basename(f).startsWith(n)))
  : files;

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: WIDTH, height: HEIGHT },
  deviceScaleFactor: 2,
});
const page = await context.newPage();
let problems = 0;
for (const file of selected) {
  await page.goto(pathToFileURL(file).href, { waitUntil: "load" });
  await page.evaluate(() => document.fonts.ready);
  const report = await page.evaluate(() => {
    const out = [];
    const doc = document.documentElement;
    if (doc.scrollWidth > 1600 || doc.scrollHeight > 1000) {
      out.push(`page overflows slide: ${doc.scrollWidth}x${doc.scrollHeight}`);
    }
    for (const el of document.querySelectorAll("body *")) {
      if (el.closest("[data-allow-overflow]")) continue;
      const cs = getComputedStyle(el);
      if (cs.whiteSpace !== "nowrap" || cs.overflowX !== "visible") continue;
      if (cs.display === "inline" || cs.position === "absolute") continue;
      if (el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 0) {
        const txt = (el.textContent || "").trim().slice(0, 50);
        out.push(`nowrap overflow <${el.tagName.toLowerCase()} class="${el.className}">: "${txt}"`);
      }
      if (out.length > 8) break;
    }
    return out;
  });
  const png = flags.clip ? resolve(flags.out ?? "/tmp/slide-crop.png") : file.replace(/\.html$/, ".png");
  const clip = flags.clip
    ? (([x, y, width, height]) => ({ x, y, width, height }))(flags.clip.split(",").map(Number))
    : { x: 0, y: 0, width: WIDTH, height: HEIGHT };
  await page.screenshot({ path: png, clip });
  problems += report.length;
  console.log(`${report.length ? "WARN" : "ok  "} ${basename(png)}${report.length ? "\n  - " + report.join("\n  - ") : ""}`);
}
await browser.close();
console.log(`${selected.length} rendered, ${problems} warnings`);
