#!/usr/bin/env node
// Screenshot harness (sprint 5, U0a): every app screen from fixtures, in light and dark, at the
// widths you ask for, without a backend. See README.md next to this file.
//
//   node frontend/scripts/shots/shoot.mjs --port 5191 --out /tmp/paperz-shots/U0a \
//        [--routes library,paper-bert] [--themes light,dark] [--widths 1440,760] [--list]
//
// Needs Node >= 22.18 (runs the TypeScript modules next to it with Node's type stripping).
import { main } from "./lib/run.ts";

process.exitCode = await main(process.argv.slice(2));
