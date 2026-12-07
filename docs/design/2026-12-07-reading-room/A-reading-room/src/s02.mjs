import { slide, win, pin, rail, sidebar, icon, NEW } from "./kit.mjs";
import { library, LIVE, groupedList } from "./lib.mjs";

export function libHeader({ title = "All papers", count = "452 papers", pills, filterText = "" }) {
  return `<div class="rr-ph"><h1>${title}</h1><span class="cnt">${count}</span><span class="sp"></span>
    <span class="rr-btn primary">${icon("plus", "s14")}Add paper</span></div>
  <div class="rr-pillbar">
    <span class="rr-filter">${icon("search", "s14")}<span${filterText ? ' style="color:var(--color-ink)"' : ""}>${filterText || "Filter this list"}</span></span>
    ${pills}
    <span class="sp"></span>
    <span class="rr-pill ghost">${icon("sort", "s14")}Recently added</span>
  </div>`;
}

export function s02() {
  const pills = ["Type", "Label", "Origin", "Year"].map((p) => `<span class="rr-pill">${p}${icon("chevD", "s12")}</span>`).join("");
  const rows = [...LIVE, ...library];
  const list = groupedList(rows, (r) => ({
    hover: r.title.startsWith("Freehand"),
    stale: r.title.startsWith("Crashtral"),
  }));
  const app = `${sidebar({ active: "all", open: ["Topics"] })}
  <div class="rr-main"><div class="rr-page"><div class="rr-lib" style="max-width:928px;padding:16px 40px 0">
    ${libHeader({ pills })}
    ${list}
  </div></div></div>`;
  const body = `
  ${win({ w: 1160, h: 876, inner: app })}
  ${pin(1, 196, 116)}
  ${pin(2, 806, 92)}
  ${pin(3, 396, 148)}
  ${pin(4, 870, 172)}
  ${pin(5, 936, 518)}
  ${pin(6, 1140, 366)}
  ${pin(7, 1018, 428)}
  ${rail([
    [1, "A1 · Source list", "Places, not features: Library presets (All, Seeds, Explored, Needs PDF), label pools as disclosure groups, then Graph and Activity. Settings, admin and the user menu sit at the foot. “/” focuses Search from anywhere."],
    [2, "Filter pills", "Type, Label, Origin and Year are pills; an active filter becomes a green removable pill and is written to the URL (shareable view). The text filter narrows this list only; global search lives in the sidebar."],
    [3, "A5 · Grouped by day added", "Default sort is Recently added, so the list reads like a diary. Other sorts (title, year, citations) drop the day headings."],
    [4, "A4 · Live rows, quietly", "Rows update over SSE as papers are processed: a small ring and the current step replace the empty space, nothing else moves. Fixed 60 px rows: no layout shift."],
    [5, "A5 · Exceptions only", "Status, PDF and origin show only when unusual: “Needs PDF”, a live step, “Failed”. Ready papers with a PDF show nothing. Seeds carry a small sprout; depth is on the paper page."],
    [6, "Type tag + stale dot", "Seven muted type colours, always with a word. An amber dot after the type means some analysis output is out of date."],
    [7, "Hover = Read, Graph", "Row actions appear on hover or keyboard focus (↑ ↓ then R / G). The whole row opens the paper."],
  ], { gap: 13 })}
  `;
  return slide({
    num: 2, title: "Library — light",
    sub: "A reading list, not a table: serif titles, one meta line, and only the exceptions call for attention.",
    body,
    foot: "Real sample rows (452 in library). Today’s two live rows, the stale dot and the sidebar counts other than 452 / 111 are illustrative.",
  });
}
