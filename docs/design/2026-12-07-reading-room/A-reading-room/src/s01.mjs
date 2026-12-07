import { slide, typeTag } from "./kit.mjs";

export const IDEAS = [
  ["A1", "Source list", "A quiet sidebar of places: Library, Labels, Graph, Activity; Settings and admin last. Collapses to a 56 px rail, becomes a drawer under 900 px."],
  ["A2", "Essentials header", "A paper opens on what it is, who wrote it, Read, the TL;DR and its labels. Nothing else is on screen."],
  ["A3", "Disclosure stack", "Everything else is one row each (Summary, References, Details, Analysis…) with a live one-line preview; rows unfold in place."],
  ["A4", "Quiet status", "One status line, only while something is running or wrong. Staleness is a single amber dot on the affected row."],
  ["A5", "Exceptions-only list", "Library rows read like a reading list: serif title, one meta line. Status, PDF and origin appear only when unusual."],
  ["A6", "Margin notes", "In the reader, annotations sit in the page margin beside their highlight; the per-page list stays one click away."],
  ["A7", "Review as an article", "A label's review page is typeset like an essay, with citations that open hover cards; the papers list folds below."],
];
export const SUPPORT = [
  ["A8", "Refine", "search mode, scope and filters folded into one disclosure."],
  ["A9", "Control capsule", "graph controls in one floating capsule, node sheet on the right."],
  ["A10", "Step track", "the running item as a 5-step track with elapsed time."],
  ["A11", "Appearance", "Light / Dark / Auto in the user menu (the product has no switch today)."],
];

function palette(theme, x, y, w) {
  const sw = (v, name) => `<div><i style="background:var(${v})"></i><b>${name}</b><span>${v.replace("--color-", "")}</span></div>`;
  const types = ["Method / tool / algorithm", "Theory / framework", "Proof / formal result", "Review / survey", "Opinion / perspective", "Observation / dataset", "Experiment"]
    .map((t) => typeTag(t)).join("");
  const edges = [["uses_data", "Uses data"], ["uses_method", "Uses method"], ["builds_on", "Builds on"], ["compares_against", "Compares"], ["supports", "Supports"], ["contradicts", "Contradicts"], ["background", "Background"]]
    .map(([k, n]) => `<span class="c-${k}">${n}</span>`).join("");
  return `<div class="ax-pal theme-${theme}" style="left:${x}px;top:${y}px;width:${w}px;height:298px;background:var(--color-bg)">
  <div class="hd"><b>${theme === "light" ? "Light · warm paper" : "Dark · warm charcoal"}</b><span>${theme === "light" ? "off-white page, white surfaces, ink text" : "no blue-black; greens lifted for contrast"}</span></div>
  <div class="ax-sw">
    ${sw("--color-bg", "Page")}${sw("--color-sidebar", "Sidebar")}${sw("--color-surface", "Surface")}${sw("--color-surface-sunk", "Track")}
    ${sw("--color-ink", "Ink")}${sw("--color-ink-2", "Muted ink")}${sw("--color-accent", "Accent")}${sw("--color-amber", "Stale")}
  </div>
  <div class="ax-dots">${types}</div>
  <div class="ax-edges">${edges}</div>
</div>`;
}

export function s01() {
  const ideas = IDEAS.map(([id, n, d]) => `<div class="ax-idea"><span class="id">${id}</span><div><h4>${n}</h4><p>${d}</p></div></div>`).join("");
  const sup = SUPPORT.map(([id, n, d]) => `<div class="ax-idea small"><span class="id">${id}</span><div><h4>${n}</h4><p>${d}</p></div></div>`).join("");
  const SERIF = 'font-family:ui-serif,&quot;New York&quot;,&quot;Iowan Old Style&quot;,Charter,Georgia,serif';
  const ts = [
    ["31 / 37 serif", `<span style="${SERIF};font-size:31px;font-weight:600;letter-spacing:-.012em">Paper title</span>`],
        ["28 / 34 serif", `<span style="${SERIF};font-size:28px;font-weight:600">All papers</span>`],
    ["19 / 29 serif", `<span style="${SERIF};font-size:19px">TL;DR, the paragraph you read first</span>`],
    ["17 / 27 serif", `<span style="${SERIF};font-size:17px">Summary prose, abstract, review pages</span>`],
    ["15 / 22 sans", `<span style="font-size:15px">Interface base · rows, buttons, menus</span>`],
    ["13 / 18 sans", `<span style="font-size:13px;color:var(--deck-muted)">Meta line · authors · venue · year</span>`],
    ["11 / 14 caps", `<span style="font-size:11px;font-weight:600;letter-spacing:.07em;text-transform:uppercase;color:var(--deck-muted)">Section label</span>`],
  ].map(([m, s]) => `<div class="ax-ts"><span class="m">${m}</span><span class="s">${s}</span></div>`).join("");
  const sp = [4, 8, 12, 16, 24, 32, 48].map((v) => `<div><i style="height:${v}px"></i>${v}</div>`).join("");
  const rad = [["xs", 5], ["sm", 8], ["md", 10], ["lg", 14], ["xl", 20]].map(([n, v]) => `<div><i style="border-top-left-radius:${v}px"></i>${n} ${v}</div>`).join("");
  const elev = [["xs", "0 0 0 1px rgba(38,34,29,.07), 0 1px 1px rgba(38,34,29,.03)", "rows"], ["sm", "0 0 0 1px rgba(38,34,29,.07), 0 1px 3px rgba(38,34,29,.06)", "groups"], ["md", "0 0 0 1px rgba(38,34,29,.08), 0 10px 28px -8px rgba(38,34,29,.2)", "menus"], ["lg", "0 0 0 1px rgba(38,34,29,.08), 0 24px 60px -16px rgba(38,34,29,.3)", "sheets"]]
    .map(([n, s, u]) => `<div style="box-shadow:${s}">${n} · ${u}</div>`).join("");
  const curve = (pts) => `<svg class="ax-curve" viewBox="0 0 200 38" preserveAspectRatio="none"><path d="M4 34 ${pts}" fill="none" stroke="var(--proposal)" stroke-width="2" stroke-linecap="round"/><path d="M4 34H196" stroke="var(--deck-line)" stroke-width="1"/></svg>`;
  const body = `
  <div class="ax" style="left:0;top:4px;width:560px">
    <div class="ax-sentence">A calm, editorial library: a quiet sidebar for places, and every paper reads as <em>one column that unfolds only where you ask</em>.</div>
  </div>
  <div class="ax ax-ideas" style="left:0;top:146px;width:560px">${ideas}<div style="height:6px"></div>${sup}</div>

  ${palette("light", 592, 0, 452)}
  ${palette("dark", 1052, 0, 452)}

  <div class="ax-card" style="left:592px;top:314px;width:452px;height:300px"><span class="k">Type · serif reads, sans operates</span>${ts}
    <p style="font-size:11.5px;line-height:15px;color:var(--deck-muted);margin-top:8px">Serif: New York, else Iowan Old Style, Charter. Sans: system-ui.</p></div>
  <div class="ax-card" style="left:1052px;top:314px;width:452px;height:300px">
    <span class="k">Spacing · 4 px base</span><div class="ax-sp">${sp}</div>
    <span class="k" style="margin-top:20px">Radii</span><div class="ax-rad">${rad}</div>
    <span class="k" style="margin-top:20px">Elevation · hairline + soft drop, never animated</span><div class="ax-elev">${elev}</div>
  </div>

  <div class="ax-card" style="left:592px;top:630px;width:912px;height:246px"><span class="k">Motion · one signature move, everything else is a fade</span>
    <div class="ax-mo">
      <div>${curve("C 40 4, 90 4, 196 4")}<h5>Unfold</h5><p>A row opens in place; content fades in and rises 6 px, rows below slide by transform (FLIP).</p><span class="tm">240 ms · ease-out</span></div>
      <div>${curve("C 60 34, 90 4, 196 4")}<h5>Page turn</h5><p>Changing place cross-fades with an 8 px rise. The sidebar never moves; only the page does.</p><span class="tm">200 ms · ease-out</span></div>
      <div>${curve("C 30 4, 70 4, 196 4")}<h5>Lift</h5><p>Popovers, menus and sheets scale from 0.97 at their trigger with opacity. Shadows are static.</p><span class="tm">180 ms in · 120 ms out</span></div>
      <div>${curve("L 196 4")}<h5>Reduced motion</h5><p>With prefers-reduced-motion every move becomes a cross-fade; nothing travels.</p><span class="tm">120 ms · linear opacity</span></div>
    </div>
    <p style="font-size:12px;line-height:16px;color:var(--deck-muted);margin-top:14px;padding-top:10px;border-top:1px solid var(--deck-line)">Only <b style="color:var(--deck-fg)">transform</b> and <b style="color:var(--deck-fg)">opacity</b> are ever animated. No height transitions, no animated shadows, one small blur (graph capsule). Storyboards on slide 12.</p>
  </div>`;
  return slide({
    num: 1, title: "Concept — Reading Room",
    sub: "Seven named ideas and the tokens behind them. Every screen is a column of reading text with the machinery folded away.",
    body,
    foot: "Tokens: tokens.css (maps 1:1 to a Tailwind v4 @theme) · components: app.css",
  });
}
