import { slide, win, pin, rail, sidebar, icon } from "./kit.mjs";
import { library, groupedList } from "./lib.mjs";
import { libHeader } from "./s02.mjs";

export function s03() {
  const pills = `<span class="rr-pill">Type${icon("chevD", "s12")}</span>
    <span class="rr-pill" style="box-shadow:0 0 0 2px var(--color-focus), var(--shadow-xs)">Label${icon("chevD", "s12")}</span>
    <span class="rr-pill on">Origin: Seeds<span class="x">${icon("x", "s12")}</span></span>
    <span class="rr-pill">Year${icon("chevD", "s12")}</span>`;
  const seeds = library.filter((r) => r.is_seed);
  const list = groupedList(seeds, (r) => ({ sel: r.title.startsWith("The importance of mixed") }));
  const item = (name, n, extra = "", hi = false) =>
    `<div class="rr-mi${hi ? " hi" : ""}"><span class="dotp" style="width:6px;height:6px;border-radius:50%;background:currentColor;opacity:.45"></span><span>${name}</span>${extra}<span class="r tnum">${n}</span></div>`;
  const pop = `<div class="rr-pop" style="left:326px;top:150px;width:320px">
    <div style="display:flex;align-items:center;gap:8px;height:34px;padding:0 10px;margin-bottom:4px;border-radius:var(--radius-sm);background:var(--color-surface-2);color:var(--color-ink-2);font-size:13px">${icon("search", "s14")}<span>Search 111 labels and aliases</span></div>
    <div class="rr-mh caps">Topics</div>
    ${item("Agent Harness", 6)}
    ${item("Contrastive Learning", 8, "", true)}
    ${item("Cross-Modal Encoder", 3)}
    ${item("Explicit Dynamics", 5)}
    <div class="rr-mh caps">Methods</div>
    ${item("Physics Transformer", 4)}
    ${item("Vision Transformer", 5)}
    <div class="rr-mh caps" style="display:flex;align-items:center;gap:8px">My labels <span class="rr-tag" style="height:18px;font-size:10px;text-transform:none;letter-spacing:0">manual</span></div>
    ${item("AI Benchmark", 3)}
    <div class="rr-msep"></div>
    <div class="rr-mi" style="color:var(--color-ink-2);font-size:12.5px">${icon("chevUD", "s14")}<span>↑ ↓ to move, ↵ to filter, ⌘↵ to open the label</span></div>
  </div>`;
  const app = `${sidebar({ active: "seeds", open: ["Topics"] })}
  <div class="rr-main"><div class="rr-page"><div class="rr-lib" style="max-width:928px;padding:16px 40px 0">
    ${libHeader({ title: "Seeds", count: "41 papers · added by you", pills })}
    ${list}
  </div></div>${pop}</div>`;
  const body = `
  ${win({ w: 1160, h: 876, theme: "dark", inner: app })}
  ${pin(1, 196, 168)}
  ${pin(2, 878, 146)}
  ${pin(3, 752, 70)}
  ${pin(4, 250, 480)}
  ${pin(5, 1140, 470)}
  ${rail([
    [1, "Sidebar presets = filters", "Seeds is a preset of the Origin filter (L3), so the pill bar shows it as an active pill and the URL is the same as choosing it by hand."],
    [2, "One label combobox", "Every active pool in one list, grouped by pool name, matching names and aliases. Manual pools are marked. ↵ filters; the filtered label is listed first and bold in each row."],
    [3, "Removable pills", "An active filter is a green pill with ×. Clearing it never reloads the page: the list cross-fades (120 ms) and keeps its scroll anchor."],
    [4, "Keyboard selection", "↑ ↓ move a soft green selection; ↵ opens, R reads, G opens the ego graph. Same targets as hover, so nothing is hover-only."],
    [5, "Types in dark", "Type colours are lifted, not neon: each stays above 4.5:1 for its word and the dot is never the only signal."],
  ], { gap: 16 })}
  `;
  return slide({
    num: 3, title: "Library — dark, filtered",
    sub: "Seeds view with the Label filter open: warm charcoal, lifted greens, and the same quiet rows.",
    dark: true, body,
    foot: "Real seed rows from the sample. Label counts in the combobox are illustrative (111 labels in 3 pools).",
  });
}
