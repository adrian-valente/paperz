// Shared building blocks for the Reading Room deck: icons, slide frame, sidebar, helpers.
import { esc } from "../../_shared/sample.mjs";

export const TOTAL = 13;
export const PROPOSAL = "#2E6A57";

// ---------- Icons: 24 grid, 1.6 stroke, round caps ----------
const P = {
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
  books: '<path d="M4 19.5V5.5A1.5 1.5 0 0 1 5.5 4H9v16H5.5A1.5 1.5 0 0 1 4 19.5z"/><path d="M9 4h4v16H9"/><path d="M15.2 5.2l3.4-.9 2.9 14.5-3.4.9z"/>',
  seed: '<path d="M12 20v-7"/><path d="M12 13c0-4 2.6-6.5 7-6.5 0 4.2-2.8 6.5-7 6.5z"/><path d="M12 15.5C12 12 9.8 10 6 10c0 3.4 2.3 5.5 6 5.5z"/>',
  compass: '<circle cx="12" cy="12" r="8.5"/><path d="M15.5 8.5l-2 5-5 2 2-5z"/>',
  docalert: '<path d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5"/><path d="M12 11.5v3.5"/><path d="M12 17.6v.1"/>',
  tag: '<path d="M3.5 12.2V5A1.5 1.5 0 0 1 5 3.5h7.2l8.3 8.3a1.5 1.5 0 0 1 0 2.1l-6.6 6.6a1.5 1.5 0 0 1-2.1 0z"/><circle cx="8" cy="8" r="1.3"/>',
  hash: '<path d="M9 4L7.5 20M16.5 4L15 20M4.5 9h16M3.5 15h16"/>',
  graph: '<circle cx="6" cy="7" r="2.3"/><circle cx="18" cy="6" r="2.3"/><circle cx="12" cy="17.5" r="2.6"/><path d="M8.2 7.2l7.5-.8M7.2 9l3.7 6.3M16.9 8.1l-3.6 7.2"/>',
  activity: '<path d="M3 12h4l2.5-6 5 12 2.5-6h4"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/>',
  chevR: '<path d="M9 5.5l6.5 6.5L9 18.5"/>',
  chevD: '<path d="M5.5 9l6.5 6.5L18.5 9"/>',
  chevL: '<path d="M15 5.5L8.5 12l6.5 6.5"/>',
  chevUD: '<path d="M8 9.5l4-4 4 4M8 14.5l4 4 4-4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  x: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  read: '<path d="M3.5 5.5h5A3.5 3.5 0 0 1 12 9v11a2.5 2.5 0 0 0-2.5-2.5h-6z"/><path d="M20.5 5.5h-5A3.5 3.5 0 0 0 12 9v11a2.5 2.5 0 0 1 2.5-2.5h6z"/>',
  note: '<path d="M14.5 4.5l5 5L9 20H4v-5z"/><path d="M12.5 6.5l5 5"/>',
  more: '<circle cx="5.5" cy="12" r="1.1"/><circle cx="12" cy="12" r="1.1"/><circle cx="18.5" cy="12" r="1.1"/>',
  sidebar: '<rect x="3.5" y="4.5" width="17" height="15" rx="3"/><path d="M9.5 4.5v15"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  sum: '<path d="M5 6h14M5 10.5h14M5 15h9M5 19.5h6"/>',
  abstract: '<path d="M6 4.5h12M6 9h12M6 13.5h12M6 18h7"/>',
  refs: '<path d="M7 7h10M7 7l3-3M7 7l3 3"/><path d="M17 17H7M17 17l-3-3M17 17l-3 3"/>',
  out: '<path d="M5 12h12M13 7l5 5-5 5"/><path d="M5 5v14"/>',
  in: '<path d="M19 12H7M11 7l-5 5 5 5"/><path d="M19 5v14"/>',
  quote: '<path d="M9.5 7.5C6.5 8.3 5 10.3 5 13v3.5h4.5V12H7.2c.2-1.4 1-2.3 2.3-2.8zM18.5 7.5c-3 .8-4.5 2.8-4.5 5.5v3.5h4.5V12h-2.3c.2-1.4 1-2.3 2.3-2.8z"/>',
  highlight: '<path d="M14.5 4.5l5 5-7.5 7.5H7v-5z"/><path d="M4 20.5h16"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5"/><path d="M12 7.8v.1"/>',
  spark: '<path d="M12 4l1.8 5.2L19 11l-5.2 1.8L12 18l-1.8-5.2L5 11l5.2-1.8z"/>',
  cog2: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  ext: '<path d="M13.5 4.5h6v6"/><path d="M19.5 4.5L11 13"/><path d="M17 14v4.5a1.5 1.5 0 0 1-1.5 1.5h-10A1.5 1.5 0 0 1 4 18.5v-10A1.5 1.5 0 0 1 5.5 7H10"/>',
  upload: '<path d="M12 15.5V4.5M7.5 9L12 4.5 16.5 9"/><path d="M4.5 15v3a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-3"/>',
  copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
  play: '<path d="M8 5.5v13l10-6.5z"/>',
  pause: '<path d="M9 5.5v13M15 5.5v13"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  file: '<path d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5"/>',
  folder: '<path d="M3.5 7A1.5 1.5 0 0 1 5 5.5h4.2l2 2.2H19A1.5 1.5 0 0 1 20.5 9.2v8.3A1.5 1.5 0 0 1 19 19H5a1.5 1.5 0 0 1-1.5-1.5z"/>',
  list: '<path d="M9 6.5h11M9 12h11M9 17.5h11"/><circle cx="4.8" cy="6.5" r=".9"/><circle cx="4.8" cy="12" r=".9"/><circle cx="4.8" cy="17.5" r=".9"/>',
  toc: '<path d="M4 6h10M4 10h16M7 14h13M7 18h10"/>',
  zoomin: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2M8.5 11h5M11 8.5v5"/>',
  zoomout: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2M8.5 11h5"/>',
  layers: '<path d="M12 4l8.5 4.5L12 13 3.5 8.5z"/><path d="M3.5 12.5L12 17l8.5-4.5"/><path d="M3.5 16.5L12 21l8.5-4.5"/>',
  target: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3.5"/>',
  user: '<circle cx="12" cy="8.5" r="3.5"/><path d="M5 19.5c1.2-3.3 3.8-5 7-5s5.8 1.7 7 5"/>',
  key: '<circle cx="8" cy="15" r="3.5"/><path d="M10.5 12.5L19 4M16 7l2.5 2.5M14 9l2 2"/>',
  users: '<circle cx="9" cy="8.5" r="3.2"/><path d="M3 19c1-3 3.2-4.6 6-4.6s5 1.6 6 4.6"/><path d="M15.5 5.6a3.2 3.2 0 0 1 0 5.8M17.5 14.7c1.7.6 2.9 2 3.5 4.3"/>',
  mail: '<rect x="3.5" y="5.5" width="17" height="13" rx="2"/><path d="M4 7l8 6 8-6"/>',
  tree: '<path d="M5 4.5v15M5 8h6M5 15h6"/><rect x="11" y="5.5" width="8.5" height="5" rx="1.5"/><rect x="11" y="12.5" width="8.5" height="5" rx="1.5"/>',
  prompt: '<rect x="3.5" y="5" width="17" height="14" rx="2.5"/><path d="M7.5 10l2.5 2-2.5 2M12 14.5h4.5"/>',
  cpu: '<rect x="7" y="7" width="10" height="10" rx="2"/><path d="M10 3.5V7M14 3.5V7M10 17v3.5M14 17v3.5M3.5 10H7M3.5 14H7M17 10h3.5M17 14h3.5"/>',
  chart: '<path d="M4.5 19.5h15"/><path d="M7.5 16v-5M12 16V7M16.5 16v-8"/>',
  pool: '<rect x="3.5" y="4.5" width="7" height="7" rx="2"/><rect x="13.5" y="4.5" width="7" height="7" rx="2"/><rect x="3.5" y="13.5" width="7" height="7" rx="2"/><rect x="13.5" y="13.5" width="7" height="7" rx="2"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6L7 7M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4"/>',
  moon: '<path d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10z"/>',
  auto: '<circle cx="12" cy="12" r="8"/><path d="M12 4v16" /><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor" stroke="none"/>',
  logout: '<path d="M14.5 4.5H18a1.5 1.5 0 0 1 1.5 1.5v12a1.5 1.5 0 0 1-1.5 1.5h-3.5"/><path d="M10 16l-4-4 4-4M6 12h9.5"/>',
  history: '<path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3"/><path d="M4.5 4.5v4h4"/><path d="M12 8v4.5l3 1.5"/>',
  edit: '<path d="M14.5 4.5l5 5L9 20H4v-5z"/>',
  merge: '<circle cx="6.5" cy="5.5" r="2"/><circle cx="6.5" cy="18.5" r="2"/><circle cx="17.5" cy="12" r="2"/><path d="M6.5 7.5v9M6.5 8c0 3 4.5 4 9 4"/>',
  drop: '<path d="M6 7h12M9.5 7V5h5v2M7.5 7l1 12.5h7L16.5 7"/>',
  arrowUp: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  dash: '<path d="M6 12h12"/>',
  fit: '<path d="M4 9V5.5A1.5 1.5 0 0 1 5.5 4H9M15 4h3.5A1.5 1.5 0 0 1 20 5.5V9M20 15v3.5a1.5 1.5 0 0 1-1.5 1.5H15M9 20H5.5A1.5 1.5 0 0 1 4 18.5V15"/>',
  pdf: '<path d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5"/><path d="M9 13h6M9 16.5h4"/>',
  code: '<path d="M8.5 7.5L4 12l4.5 4.5M15.5 7.5L20 12l-4.5 4.5"/>',
  globe: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.4 2.4 3.5 5.2 3.5 8.5s-1.1 6.1-3.5 8.5c-2.4-2.4-3.5-5.2-3.5-8.5S9.6 5.9 12 3.5z"/>',
  sliders: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  sort: '<path d="M7 4.5v15M4 16.5l3 3 3-3M17 19.5v-15M14 7.5l3-3 3 3"/>',
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
};
export function icon(name, cls = "") {
  const d = P[name];
  if (!d) throw new Error("no icon " + name);
  return `<svg class="i ${cls}" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
}

/** Small progress ring (Activity is busy). frac 0..1 */
export function ring(frac = 0.35, size = 14, cls = "rr-ring") {
  const r = size / 2 - 1.75, c = 2 * Math.PI * r;
  return `<svg class="${cls}" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}"><circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--color-line-strong)" stroke-width="2"/><circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--color-accent-text)" stroke-width="2" stroke-linecap="round" stroke-dasharray="${(c * frac).toFixed(2)} ${c.toFixed(2)}" transform="rotate(-90 ${size / 2} ${size / 2})"/></svg>`;
}

// ---------- Type helpers ----------
export const TYPE_KEY = {
  "Method / tool / algorithm": "method", "Theory / framework": "theory", "Proof / formal result": "proof",
  "Review / survey": "review", "Opinion / perspective": "opinion", "Observation / dataset": "observation",
  "Experiment": "experiment",
};
export const TYPE_SHORT = {
  method: "Method", theory: "Theory", proof: "Proof", review: "Review", opinion: "Opinion",
  observation: "Observation", experiment: "Experiment", none: "Not classified",
};
export function typeTag(primary, extra = "") {
  const k = TYPE_KEY[primary] ?? "none";
  return `<span class="rr-type t-${k}${k === "none" ? " none" : ""}">${TYPE_SHORT[k]}${extra}</span>`;
}
export const CITE_KEY = {
  "Uses data / resource": "uses_data", "Uses method / tool": "uses_method", "Builds on": "builds_on",
  "Compares against": "compares_against", "Supports": "supports", "Contradicts": "contradicts", "Background": "background",
};
export const CITE_SHORT = {
  uses_data: "Uses data", uses_method: "Uses method", builds_on: "Builds on", compares_against: "Compares",
  supports: "Supports", contradicts: "Contradicts", background: "Background",
};
export function citeChip(name) {
  const k = CITE_KEY[name] ?? "background";
  return `<span class="rr-cite c-${k}">${CITE_SHORT[k]}</span>`;
}

// ---------- Slide frame ----------
export function slide({ num, title, sub, dark = false, body, foot = "", extraHead = "" }) {
  const n = String(num).padStart(2, "0");
  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>A · ${esc(title)}</title>
<link rel="stylesheet" href="../_shared/deck.css">
<link rel="stylesheet" href="tokens.css"><link rel="stylesheet" href="app.css"><link rel="stylesheet" href="deck-a.css">${extraHead}
</head><body>
<div class="slide${dark ? " deck-dark" : ""}" style="--proposal:${PROPOSAL}">
  <header class="deck-head">
    <span class="deck-tag"><b>A</b>Reading Room</span>
    <div class="deck-titles"><div class="deck-title">${title}</div>
      <div class="deck-sub">${sub}</div></div>
    <span class="deck-num">${n} / ${TOTAL}</span>
  </header>
  <main class="deck-stage">
${body}
  </main>
  <footer class="deck-foot">paperz redesign · 2026-12-07 · Proposal A<span class="sp">${foot}</span></footer>
</div></body></html>
`;
}

export function win({ x = 0, y = 0, w = 1160, h = 876, theme = "light", inner, style = "" }) {
  return `<div class="win theme-${theme}" style="left:${x}px;top:${y}px;width:${w}px;height:${h}px;${style}"><div class="rr-app">${inner}</div></div>`;
}
export function pin(n, x, y) {
  return `<span class="pin" style="left:${x}px;top:${y}px">${n}</span>`;
}
export function rail(notes, { w = 310, gap = 14, head = "", after = "" } = {}) {
  return `<aside class="rail" style="width:${w}px;gap:${gap}px">${head}${notes
    .map(([n, h, p]) => `<div class="note"><span class="n">${n}</span><div><h4>${h}</h4><p>${p}</p></div></div>`)
    .join("")}${after}</aside>`;
}
export const NEW = '<span class="new">new</span>';

// ---------- A1 Sidebar ----------
const POOLS_SIDEBAR = {
  Topics: [["Agent Harness", 6], ["Explicit Dynamics", 5], ["Neural Operator", 4], ["Multimodal Embedding", 7]],
  Methods: [["Physics Transformer", 4], ["Contrastive Learning", 8]],
  "My labels": [["AI Benchmark", 3]],
};
/**
 * opts.active: "all" | "seeds" | "explored" | "needs" | "graph" | "activity" | "settings" | "label:<name>" | "search" | null
 * opts.open: pools expanded (default ["Topics"])
 * opts.busy: Activity ring
 */
export function sidebar(opts = {}) {
  const { active = "all", open = ["Topics"], busy = true, searchText = "", attrib = true } = opts;
  const it = (key, ic, label, right = "") =>
    `<div class="rr-item${active === key ? " on" : ""}">${icon(ic)}<span>${label}</span>${right}</div>`;
  const pools = Object.entries(POOLS_SIDEBAR)
    .map(([pool, labels]) => {
      const isOpen = open.includes(pool);
      let h = `<div class="rr-item">${icon(isOpen ? "chevD" : "chevR", "disc")}${icon(pool === "My labels" ? "tag" : "hash")}<span>${pool}</span></div>`;
      if (isOpen)
        h += labels
          .map(([l, c]) => `<div class="rr-item sub${active === "label:" + l ? " on" : ""}"><span class="dotp"></span><span>${l}</span><span class="ct">${c}</span></div>`)
          .join("");
      return h;
    })
    .join("");
  return `<nav class="rr-side">
  <div class="rr-side-top"><span class="rr-brand"><span class="mark">${icon("read")}</span>paperz</span><span class="tog">${icon("sidebar")}</span></div>
  <div class="rr-search"${active === "search" ? ' style="box-shadow:0 0 0 2px var(--color-accent-text)"' : ""}>${icon("search", "s14")}<span${searchText ? ' style="color:var(--color-ink)"' : ""}>${searchText || "Search"}</span><span class="k-hint">/</span></div>
  <div class="rr-sec"><span class="caps">Library</span></div>
  ${it("all", "books", "All papers", '<span class="ct">452</span>')}
  ${it("seeds", "seed", "Seeds", '<span class="ct">41</span>')}
  ${it("explored", "compass", "Explored", '<span class="ct">411</span>')}
  ${it("needs", "docalert", "Needs PDF", '<span class="badge-amber">37</span>')}
  <div class="rr-sec"><span class="caps">Labels</span></div>
  ${pools}
  <div class="rr-item link">${icon("pool")}<span>All labels</span><span class="ct">111</span></div>
  <div class="rr-sec"><span class="caps">Explore</span></div>
  ${it("graph", "graph", "Graph")}
  ${it("activity", "activity", "Activity", busy ? `<span class="ring">${ring(0.62, 14)}</span>` : "")}
  <div class="rr-side-sp"></div>
  <div class="rr-side-foot">
    ${it("settings", "gear", "Settings")}
    <div class="rr-user"><span class="rr-avatar">JD</span><span><div class="nm">Jane Doe</div><div class="rl">Admin</div></span><span style="margin-left:auto;color:var(--color-ink-3)">${icon("chevUD", "s14")}</span></div>
    ${attrib ? '<div class="rr-attrib">Paper data from <u>Semantic Scholar</u>, <u>Crossref</u>, <u>arXiv</u></div>' : ""}
  </div>
</nav>`;
}

/** Collapsed icon rail. */
export function railbar(active = "all", busy = true) {
  const ri = (k, ic, extra = "") => `<span class="ri${active === k ? " on" : ""}">${icon(ic, "s18")}${extra}</span>`;
  return `<nav class="rr-railbar">
  ${ri("toggle", "sidebar")}
  <span class="sep"></span>
  ${ri("search", "search")}
  ${ri("all", "books")}
  ${ri("needs", "docalert")}
  ${ri("labels", "hash")}
  ${ri("graph", "graph")}
  ${ri("activity", "activity", busy ? `<span style="position:absolute;right:4px;top:4px">${ring(0.62, 10)}</span>` : "")}
  <span style="flex:1"></span>
  ${ri("settings", "gear")}
  <span class="rr-avatar" style="margin-top:6px">JD</span>
</nav>`;
}

export function topbar(left, right = "") {
  return `<div class="rr-topbar">${left}<span class="sp"></span>${right}</div>`;
}
export function crumb(label) {
  return `<span class="rr-crumb">${icon("chevL", "s14")}${label}</span>`;
}
