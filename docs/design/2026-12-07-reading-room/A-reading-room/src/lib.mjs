// A5 Exceptions-only list: library rows built from the real sample.
import { library, esc } from "../../_shared/sample.mjs";
import { icon, ring, typeTag } from "./kit.mjs";

export const DAY = {
  "2026-12-07": "Today",
  "2026-12-05": "Saturday 5 December",
  "2026-12-01": "Tuesday 1 December",
  "2026-11-30": "Monday 30 November",
  "2026-11-29": "Sunday 29 November",
  "2026-11-27": "Friday 27 November",
};

/** Two live rows (illustrative): Freehand's references being explored right now. */
export const LIVE = [
  {
    title: "SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering",
    authors3: ["John Yang", "Carlos E. Jimenez", "Alexander Wettig"], n_authors: 7, year: 2024,
    venue: "Neural Information Processing Systems", primary_type: "Method / tool / algorithm", labels: null,
    status: "analyzing", pdf_status: "found", is_seed: false, added: "2026-12-07", live: "Analyzing · summary",
  },
  {
    title: "OpenHands: An Open Platform for AI Software Developers as Generalist Agents",
    authors3: ["Xingyao Wang", "Boxuan Li", "Yufan Song"], n_authors: 24, year: 2024,
    venue: "arXiv.org", primary_type: null, labels: null,
    status: "pdf_search", pdf_status: "searching", is_seed: false, added: "2026-12-07", live: "Searching PDF",
  },
];

/** The deck uses no emoji: strip pictographs that some real titles carry. */
export const noEmoji = (t) => String(t).replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "").trim();

export function authorsLine(r) {
  const a = r.authors3.slice(0, 2).join(", ");
  return r.n_authors > 2 ? `${a} +${r.n_authors - 2}` : a;
}

/**
 * One library row. opts: hover (show actions), sel (keyboard selection), stale (amber dot on type),
 * firstLabel (filtered label first + bold)
 */
export function libRow(r, opts = {}) {
  const meta = [];
  meta.push(esc(authorsLine(r)));
  if (r.venue) meta.push(esc(r.venue));
  meta.push(String(r.year));
  let labels = r.labels ? [...r.labels] : [];
  if (opts.firstLabel && labels.includes(opts.firstLabel)) labels = [opts.firstLabel, ...labels.filter((l) => l !== opts.firstLabel)];
  let lab = "";
  if (labels.length) {
    const shown = labels.slice(0, 2).map((l) => (l === opts.firstLabel ? `<b>${esc(l)}</b>` : esc(l)));
    const more = labels.length > 2 ? ` +${labels.length - 2}` : "";
    lab = `<span class="sep">·</span><span class="lb">${shown.join(", ")}${more}</span>`;
  }
  const seed = r.is_seed ? `<span class="seed">${icon("seed", "s12")}Seed</span><span class="sep">·</span>` : "";
  let exc = "";
  if (r.live) exc = `<span class="rr-exc live">${ring(0.55, 12)}${r.live}</span>`;
  else if (r.status === "needs_pdf") exc = `<span class="rr-exc amber">Needs PDF</span>`;
  else if (r.status === "failed") exc = `<span class="rr-exc" style="color:var(--color-danger)">Failed</span>`;
  const stale = opts.stale ? ` <span class="rr-dot-amber" title="Analysis out of date" style="margin-left:2px"></span>` : "";
  const actions = opts.hover
    ? `<span class="rr-btn sm">${icon("read", "s14")}Read</span><span class="rr-btn sm">${icon("graph", "s14")}Graph</span>`
    : "";
  const type = `<span style="width:104px;display:inline-flex;justify-content:flex-end">${typeTag(r.primary_type, stale)}</span>`;
  return `<div class="rr-lrow${opts.hover ? " hover" : ""}${opts.sel ? " sel" : ""}">
  <div style="min-width:0"><div class="tt">${esc(noEmoji(r.title))}</div><div class="mt">${seed}${meta.join('<span class="sep">·</span>')}${lab}</div></div>
  <div class="rt">${exc}${actions}${type}</div>
</div>`;
}

export function groupHead(date, n) {
  return `<div class="rr-lgh"><span class="d">${DAY[date] ?? date}</span><span class="n">${n} ${n === 1 ? "paper" : "papers"}</span></div>`;
}

/** Rows grouped by added date (sample order kept inside a day). */
export function groupedList(rows, rowOpts = () => ({})) {
  const groups = new Map();
  for (const r of rows) {
    if (!groups.has(r.added)) groups.set(r.added, []);
    groups.get(r.added).push(r);
  }
  let h = "";
  for (const [d, rs] of [...groups.entries()].sort((a, b) => (a[0] < b[0] ? 1 : -1))) {
    h += groupHead(d, rs.length) + rs.map((r) => libRow(r, rowOpts(r))).join("");
  }
  return h;
}

export { library, esc };
