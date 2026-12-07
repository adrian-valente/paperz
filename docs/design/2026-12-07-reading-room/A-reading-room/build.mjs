// Builds Proposal A's static slide HTML from the shared sample data.
//   node docs/design/2026-12-07-reading-room/A-reading-room/build.mjs [01 02 …]
import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const only = process.argv.slice(2);

const SLIDES = [
  ["01-concept", "s01"],
  ["02-library-light", "s02"],
  ["03-library-dark", "s03"],
  ["04-paper-bert", "s04"],
  ["05-paper-freehand-expanded", "s05"],
  ["06-graph", "s06"],
  ["07-search", "s07"],
  ["08-reader", "s08"],
  ["09-labels-review", "s09"],
  ["10-activity-admin", "s10"],
  ["11-information-map", "s11"],
  ["12-motion-performance", "s12"],
  ["13-narrow-window", "s13"],
];

for (const [file, mod] of SLIDES) {
  if (only.length && !only.some((n) => file.startsWith(n))) continue;
  let m;
  try {
    m = await import(`./src/${mod}.mjs`);
  } catch (e) {
    if (e.code === "ERR_MODULE_NOT_FOUND" && String(e.message).includes(`${mod}.mjs`)) continue;
    throw e;
  }
  writeFileSync(join(here, `${file}.html`), m[mod]());
  console.log("built", file);
}
