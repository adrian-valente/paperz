/**
 * pdf.js setup for the reader. Import `Document`, `Page` and `pdfjs` from here, never from
 * `react-pdf` directly: this module sets the worker URL after `react-pdf` has set its default, so
 * the worker always comes from our own bundle.
 *
 * The data files (cMaps, standard fonts, wasm decoders, ICC profiles) are copied to `/pdfjs/` by
 * `vite-plugin-static-copy` (vite.config.ts) and served by Vite in dev and by Caddy in the build.
 * In vitest, mock this module (`components/reader/pdfjs-fake.tsx`; jsdom has no canvas); real
 * rendering is covered by E2E.
 */

import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { Document, Outline, Page, pdfjs, Thumbnail } from "react-pdf";

import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

const PDFJS_BASE = "/pdfjs/";

/**
 * Options for every `<Document options={…}>`. Stable object identity on purpose: react-pdf
 * reloads the document when the options object changes.
 */
export const pdfDocumentOptions = Object.freeze({
  cMapUrl: `${PDFJS_BASE}cmaps/`,
  cMapPacked: true,
  standardFontDataUrl: `${PDFJS_BASE}standard_fonts/`,
  wasmUrl: `${PDFJS_BASE}wasm/`,
  iccUrl: `${PDFJS_BASE}iccs/`,
  // The files API is same-origin and authenticated by the session cookie.
  withCredentials: true,
});

export { Document, Outline, Page, pdfjs, Thumbnail };
