import { slide, icon } from "./kit.mjs";

const FW = 182, FH = 148;
function frame(t, inner, { theme = "light" } = {}) {
  return `<div class="sb-f theme-${theme}" style="width:${FW}px;height:${FH}px;background:var(--color-bg);color:var(--color-ink);font-family:var(--font-sans)"><span class="sb-t">${t}</span>${inner}</div>`;
}
// --- Unfold mini stack ---
function miniRow(name, { chev = 0, y, shift = 0, pressed = false, op = 1 }) {
  return `<div style="position:absolute;left:0;right:0;top:${y}px;height:28px;display:flex;align-items:center;gap:7px;padding:0 10px;font-size:11.5px;font-weight:560;background:${pressed ? "var(--color-surface-2)" : "var(--color-surface)"};box-shadow:inset 0 1px 0 var(--color-line);transform:translateY(${shift}px);opacity:${op}">
    <span style="flex:1">${name}</span><span style="display:inline-flex;color:var(--color-ink-3);transform:rotate(${chev}deg)">${icon("chevR", "s12")}</span></div>`;
}
function unfold(stage) {
  // stage: 0..3 ; panel height 56
  const P = 56;
  const eases = [0, 0.62, 0.93, 1]; // ease-out progress at 0, 80, 160, 240 ms
  const e = eases[stage];
  const open = stage > 0;
  const shift = open ? -P * (1 - e) : 0;
  const cardH = 28 * 3 + (open ? P * e : 0);
  const content = open ? `<div style="position:absolute;left:10px;right:10px;top:${28 + 8}px;opacity:${e};transform:translateY(${-6 * (1 - e)}px)">
      ${[100, 92, 96, 60].map((w) => `<div style="height:5px;border-radius:2px;background:var(--color-line-strong);width:${w}%;margin-bottom:6px"></div>`).join("")}</div>` : "";
  return `<div style="position:absolute;left:12px;right:12px;top:30px;height:${cardH.toFixed(0)}px;border-radius:10px;background:var(--color-surface);box-shadow:var(--shadow-sm);overflow:hidden">
    ${miniRow("Summary", { chev: open ? 90 * Math.min(1, e * 1.3) : 0, y: 0, pressed: stage === 0 })}
    ${content}
    ${miniRow("Abstract", { y: 28 + (open ? P : 0), shift })}
    ${miniRow("References", { y: 56 + (open ? P : 0), shift })}
  </div>`;
}
// --- Page turn mini windows ---
function miniLib(op = 1, dy = 0) {
  return `<div style="position:absolute;left:34px;right:8px;top:26px;bottom:0;opacity:${op};transform:translateY(${dy}px)">
    <div style="height:9px;width:44%;border-radius:3px;background:var(--color-ink);opacity:.75;margin-bottom:10px"></div>
    ${[0, 1, 2, 3, 4].map(() => `<div style="padding:5px 0;border-bottom:1px solid var(--color-line)"><div style="height:5px;width:86%;border-radius:2px;background:var(--color-ink);opacity:.55"></div><div style="height:4px;width:58%;border-radius:2px;background:var(--color-line-strong);margin-top:4px"></div></div>`).join("")}
  </div>`;
}
function miniPaper(op = 1, dy = 0) {
  return `<div style="position:absolute;left:44px;right:18px;top:24px;bottom:0;opacity:${op};transform:translateY(${dy}px)">
    <div style="height:4px;width:40%;border-radius:2px;background:var(--color-line-strong);margin-bottom:6px"></div>
    <div style="height:8px;width:92%;border-radius:3px;background:var(--color-ink);opacity:.8;margin-bottom:4px"></div>
    <div style="height:8px;width:60%;border-radius:3px;background:var(--color-ink);opacity:.8;margin-bottom:8px"></div>
    <div style="display:flex;gap:4px;margin-bottom:8px"><span style="width:26px;height:9px;border-radius:3px;background:var(--color-accent)"></span><span style="width:22px;height:9px;border-radius:3px;background:var(--color-surface);box-shadow:var(--shadow-xs)"></span></div>
    ${[100, 96, 70].map((w) => `<div style="height:5px;width:${w}%;border-radius:2px;background:var(--color-ink);opacity:.45;margin-bottom:5px"></div>`).join("")}
    <div style="margin-top:8px;height:42px;border-radius:6px;background:var(--color-surface);box-shadow:var(--shadow-xs)"></div>
  </div>`;
}
const miniSide = `<div style="position:absolute;left:0;top:0;bottom:0;width:26px;background:var(--color-sidebar);border-right:1px solid var(--color-line)">${[0, 1, 2, 3, 4].map((i) => `<div style="height:5px;width:14px;margin:${i === 0 ? 30 : 8}px 6px 0;border-radius:2px;background:${i === 1 ? "var(--color-accent)" : "var(--color-line-strong)"}"></div>`).join("")}</div>`;
// --- Lift: Add paper sheet ---
function sheet(scale, op, filled) {
  return `<div style="position:absolute;right:10px;top:50px;width:150px;padding:9px;border-radius:12px;background:var(--color-surface);box-shadow:var(--shadow-md);transform-origin:100% 0;transform:scale(${scale});opacity:${op};font-size:10px;line-height:13px">
    <div style="font-weight:650;font-size:11px">Add paper</div>
    <div style="margin-top:6px;height:20px;border-radius:6px;background:var(--color-surface-2);display:flex;align-items:center;padding:0 6px;font-family:var(--font-mono);font-size:9.5px;color:${filled ? "var(--color-ink)" : "var(--color-ink-2)"}">${filled ? "1810.04805" : "DOI, arXiv ID or URL"}</div>
    ${filled ? `<div style="margin-top:6px;color:var(--color-ink-2)">Already in your library</div><div class="serif" style="margin-top:2px;font-weight:600;color:var(--color-accent-text)">BERT: Pre-training… ›</div>` : ""}
  </div>`;
}
const addBtn = (pressed) => `<div style="position:absolute;right:10px;top:28px;height:18px;padding:0 8px;border-radius:6px;background:var(--color-accent);color:#fff;font-size:10px;font-weight:600;display:flex;align-items:center;opacity:${pressed ? 0.8 : 1}">+ Add paper</div>`;

function row(y, title, desc, timing, frames) {
  return `<div class="sb-row" style="top:${y}px;grid-template-columns:186px repeat(${frames.length}, ${FW}px)">
    <div class="sb-lab"><h4>${title}</h4><p>${desc}</p><span class="tm">${timing}</span></div>
    ${frames.join("")}</div>`;
}

export function s12() {
  const r1 = row(0, "A3 · Unfold", "FLIP: the open state is applied at once; rows below start where they were (translateY −Δ) and glide to 0. Content fades in and rises 6 px.", "240 ms · ease-out (.22,.8,.24,1)<br>collapse 180 ms",
    [0, 1, 2, 3].map((s) => frame(["0 ms · click", "80 ms", "160 ms", "240 ms"][s], unfold(s))));
  const r2 = row(178, "Page turn", "Library → paper. The sidebar never moves; the page cross-fades and the new one rises 8 px. Skeleton rows hold the layout if data is late.", "200 ms · ease-out · old page 120 ms",
    [frame("0 ms", miniSide + miniLib()), frame("80 ms", miniSide + miniLib(0.45) + miniPaper(0.35, 5)), frame("140 ms", miniSide + miniLib(0.08) + miniPaper(0.8, 2)), frame("200 ms", miniSide + miniPaper())]);
  const r3 = row(356, "Lift", "Popovers, menus and sheets grow from their trigger: scale .97 → 1 with opacity. Here the Add paper sheet answers “Already in your library”.", "180 ms in · 120 ms out",
    [frame("0 ms · click", addBtn(true)), frame("60 ms", addBtn(false) + sheet(0.975, 0.45, false)), frame("180 ms", addBtn(false) + sheet(1, 1, false)), frame("after ↵", addBtn(false) + sheet(1, 1, true))]);
  const r4 = row(534, "Reduced motion", "prefers-reduced-motion: no travel, no scale. Unfold, page turn and lift all become a 120 ms opacity cross-fade.", "120 ms · linear opacity",
    [frame("0 ms", unfold(0)), frame("60 ms", `<div style="position:absolute;inset:0;opacity:.5">${unfold(3)}</div><div style="position:absolute;inset:0;opacity:.5">${unfold(0)}</div>`), frame("120 ms", unfold(3)), frame("dark, same", unfold(3), { theme: "dark" })]);
  const rules = [
    ["Only transform and opacity animate.", "No height, width, top or box-shadow transitions; shadows are static tokens."],
    ["Unfold is FLIP, not height.", "Animating height on a 5,000-character summary relayouts every frame; FLIP measures once and moves layers on the compositor. Panels mount on first open and stay mounted."],
    ["One blur, small.", "backdrop-filter only on the 44 px graph capsule; sheets and menus are opaque."],
    ["Virtualize every long list.", "Library (fixed 60 px rows), references and cited-by (56 px), Activity up next, reader pages (±2 rendered)."],
    ["Skeletons, not spinners; no layout shift.", "Rows, previews and counts reserve their height; the only ring is a 12 px live status."],
    ["Lazy heavy views.", "pdf.js and Cytoscape load only on their routes; the graph prefetches on hover of “Graph”."],
    ["Live, not polled.", "SSE events patch cached rows in place (TanStack Query setQueryData); nothing refetches the list."],
    ["No web fonts.", "System sans and the platform serif: zero font downloads, no flash of unstyled text."],
  ];
  const perf = `<div class="ax-card" style="left:1000px;top:0;width:504px;height:876px">
    <span class="k">Performance rules · designed in</span>
    <ul class="perf" style="list-style:none;margin:0">${rules.map(([b, s]) => `<li style="margin:0 0 11px 0;display:grid;grid-template-columns:16px 1fr;gap:6px"><span style="color:var(--proposal);font-weight:700">·</span><span><b>${b}</b> <span>${s}</span></span></li>`).join("")}</ul>
    <span class="k" style="margin-top:16px">Budgets</span>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px 18px;font-size:12.5px;line-height:17px">
      <div><b style="font-size:18px;font-weight:650;display:block">≤ 16 ms</b><span style="color:var(--deck-muted)">per frame during unfold (60 fps on a laptop)</span></div>
      <div><b style="font-size:18px;font-weight:650;display:block">≤ 100 ms</b><span style="color:var(--deck-muted)">from click to first frame of any transition</span></div>
      <div><b style="font-size:18px;font-weight:650;display:block">~25 rows</b><span style="color:var(--deck-muted)">in the DOM for a 452-paper library (view + overscan)</span></div>
      <div><b style="font-size:18px;font-weight:650;display:block">0 KB</b><span style="color:var(--deck-muted)">of fonts; icons are inline SVG</span></div>
    </div>
    <span class="k" style="margin-top:20px">Every transition, one table</span>
    <div style="font-size:12px;line-height:16px">${[
      ["Hover, press, focus ring", "120 ms", "opacity / colour"],
      ["Unfold · collapse (A3)", "240 · 180 ms", "FLIP translateY + opacity"],
      ["Page turn", "200 ms", "opacity + translateY 8 px"],
      ["Popover, menu, hover card", "180 · 120 ms", "scale .97 + opacity"],
      ["Graph node sheet", "240 ms", "translateX 24 px + opacity"],
      ["Sidebar ↔ rail · drawer", "200 ms", "translateX + FLIP column"],
      ["Live status slot (A4)", "120 ms", "cross-fade"],
      ["Reader flash", "2 × 300 ms", "opacity of a highlight layer"],
    ].map(([a, b, c]) => `<div style="display:grid;grid-template-columns:1fr 92px 170px;gap:8px;padding:4px 0;border-top:1px solid var(--deck-line)"><span>${a}</span><span style="font-family:ui-monospace,Menlo,monospace;font-size:11px;color:var(--proposal)">${b}</span><span style="color:var(--deck-muted)">${c}</span></div>`).join("")}</div>
  </div>`;
  const body = `<div class="ax" style="left:0;top:0;width:976px;height:876px">${r1}${r2}${r3}${r4}
    <div style="position:absolute;left:0;top:716px;width:976px;display:grid;grid-template-columns:1fr 1fr 1fr;gap:16px">
      <div class="card" style="padding:14px 16px"><h4 style="font-size:13.5px">Sidebar ↔ rail</h4><p style="font-size:12px;line-height:16px;color:var(--deck-muted);margin-top:4px">Labels fade out (90 ms), the panel slides by translateX to 56 px, the content column re-centres by FLIP. 200 ms.</p></div>
      <div class="card" style="padding:14px 16px"><h4 style="font-size:13.5px">Live rows</h4><p style="font-size:12px;line-height:16px;color:var(--deck-muted);margin-top:4px">A status change cross-fades the right-hand slot of the row (120 ms). Row height never changes, so nothing below moves.</p></div>
      <div class="card" style="padding:14px 16px"><h4 style="font-size:13.5px">Flash</h4><p style="font-size:12px;line-height:16px;color:var(--deck-muted);margin-top:4px">Deep links into the reader pulse the target sentence twice: opacity of a highlight layer, 2 × 300 ms.</p></div>
    </div></div>${perf}`;
  return slide({
    num: 12, title: "Motion and performance",
    sub: "One signature move (unfold), a quiet page turn, a lift for overlays; all of it transform and opacity only.",
    body,
    foot: "Frames are drawn at the token timings; progress values follow the ease-out curve.",
  });
}
