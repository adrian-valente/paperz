import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, URL } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { normalizePath } from "vite";
import { viteStaticCopy } from "vite-plugin-static-copy";
import { defineConfig } from "vitest/config";

// pdf.js data files (sprint 4 reader): character maps for CJK/legacy fonts, the 14 standard
// fonts, the wasm image decoders and ICC color profiles. Served from our own origin under
// /pdfjs/ in dev and in the build (no CDN); see src/lib/pdfjs.ts.
const require = createRequire(import.meta.url);
const pdfjsDist = normalizePath(path.dirname(require.resolve("pdfjs-dist/package.json")));
const PDFJS_ASSET_DIRS = ["cmaps", "standard_fonts", "wasm", "iccs"] as const;

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    viteStaticCopy({
      targets: PDFJS_ASSET_DIRS.map((dir) => ({
        src: `${pdfjsDist}/${dir}/*`,
        dest: `pdfjs/${dir}`,
        rename: { stripBase: true },
      })),
    }),
  ],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  server: {
    port: 5173,
    proxy: {
      // `make dev` runs the API on :8000; SSE needs no buffering, which Vite's proxy honours.
      "/api": process.env.PAPERZ_API_URL ?? "http://localhost:8000",
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
