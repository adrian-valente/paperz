/**
 * The primitives gallery of the screenshot harness (routes `primitives`, `primitives-sheet`): the
 * primitives of `src/components/primitives` and the unedited shadcn components on the Reading Room
 * tokens, in the theme the harness stored (`@/lib/theme` applies it). Dev-only: served by Vite at
 * /scripts/shots/gallery/, never built or routed.
 */

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "@/index.css";
import { Gallery } from "./gallery";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Gallery />
  </StrictMode>,
);
