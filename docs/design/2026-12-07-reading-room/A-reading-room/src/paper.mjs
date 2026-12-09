// A2 Essentials header + A3 Disclosure stack + A4 Quiet status, built from the real sample.
import { bert, freehand, freehandUnresolved, esc, clip, authorsShort } from "../../_shared/sample.mjs";
import { icon, ring, typeTag, citeChip, CITE_KEY } from "./kit.mjs";

export { bert, freehand, esc };

// ---------- A2 Essentials header ----------
export function essentials(p, opts = {}) {
  const { status = "", venue = p.venue, labels = p.labels, tldrMargin = true, compactTldr = false, authorsOpen = false } = opts;
  const eb = [typeTag(p.classification.primary), String(p.year)];
  if (venue) eb.push(esc(venue));
  const authors = authorsOpen
    ? esc(p.authors.join(", ")) + ` <span class="more">Show less</span>`
    : esc(p.authors.slice(0, 3).join(", ")) + (p.authors.length > 3 ? ` <span class="more">+${p.authors.length - 3}</span>` : "");
  let chips = "";
  if (labels && labels.length) {
    const byPool = {};
    for (const l of labels) (byPool[l.pool] ??= []).push(l);
    const order = ["Topics", "Methods", "My labels"].filter((k) => byPool[k]);
    chips = order
      .map((pool) => `<span class="caps" style="margin-right:-2px">${pool}</span>` + byPool[pool]
        .map((l) => `<span class="rr-chip">${esc(l.label)}${l.source === "llm" ? `<span title="Suggested by the LLM" style="color:var(--color-ink-3);display:inline-flex">${icon("spark", "s12")}</span>` : ""}</span>`).join(""))
      .join('<span style="width:8px"></span>');
  } else {
    chips = `<span class="caps">Labels</span><span style="font-size:13px;color:var(--color-ink-2)">None yet</span>`;
  }
  return `<div class="rr-eyebrow">${eb.join('<span class="sep">·</span>')}</div>
  <h1 class="rr-title">${esc(p.title)}</h1>
  <div class="rr-authors">${authors}</div>
  <div class="rr-actions">
    <span class="rr-btn primary">${icon("read")}Read</span>
    <span class="rr-btn">${icon("graph")}Graph</span>
    <span class="rr-btn">${icon("note")}Note</span>
    <span class="rr-btn icon" data-more>${icon("more")}</span>
  </div>
  ${status}
  <div style="position:relative">${tldrMargin ? '<span class="caps" style="position:absolute;left:-76px;top:7px;width:56px;text-align:right">TL;DR</span>' : ""}
  <p class="rr-tldr"${compactTldr ? ' style="font-size:17.5px;line-height:27px"' : ""}>${esc(p.summary.tldr)}</p></div>
  <div class="rr-labels rr-chips">${chips}<span class="rr-chip add">${icon("plus", "s12")}Add</span></div>`;
}

export function statusLine(html) {
  return `<div class="rr-statusline">${html}</div>`;
}

// ---------- A3 Disclosure stack ----------
/** row: {ic, name, pv, pvSerif, mt, open, panel, stale, pvMuted} */
export function stackRow(r) {
  const stale = r.stale ? `<span class="rr-dot-amber" title="${esc(r.stale)}"></span>` : "";
  return `<div class="rr-row${r.open ? " open" : ""}"${r.style ? ` style="${r.style}"` : ""}>${icon(r.ic)}
    <span class="nm">${r.name}${stale}</span>
    <span class="pv${r.pvSerif ? " serif" : ""}">${r.open ? (r.openPv ?? "") : r.pv ?? ""}</span>
    <span class="mt">${r.mt ?? ""}</span>
    ${icon("chevR", "chev")}
  </div>${r.open && r.panel ? r.panel : ""}`;
}
export function stackGroup(title, rows, extra = "") {
  return `<div class="rr-stack-h"><span class="caps">${title}</span>${extra}</div>
  <div class="rr-stack">${rows.map(stackRow).join("")}</div>`;
}

// ---------- Row definitions ----------
export function bertGroups(open = {}) {
  return [
    ["Reading", [
      { ic: "sum", name: "Summary", pv: esc(bert.summary.content.key_idea), pvSerif: true, mt: "8 fields · 3 contributions", open: open.summary },
      { ic: "abstract", name: "Abstract", pv: esc(bert.abstract), pvSerif: true, open: open.abstract },
      { ic: "out", name: "References", pv: "59 in library · 4 unresolved", mt: "63", open: open.refs },
      { ic: "in", name: "Cited by", pv: "Papers in this library that cite it", mt: "49", open: open.citedby },
    ]],
    ["Yours", [
      { ic: "note", name: "Notes", pv: "Add a private note in Markdown", open: open.notes },
      { ic: "highlight", name: "Annotations", pv: "3 highlights, 1 note · pages 1 and 4", mt: "4", open: open.ann },
    ]],
    ["Record", [
      { ic: "link", name: "Links & files", pv: "PDF · arXiv · Semantic Scholar · 2 code repositories", open: open.links },
      { ic: "info", name: "Details", pv: `<span class="mono" style="font-size:12.5px">devlin2019bert</span> · arXiv 1810.04805 · DOI 10.18653/v1/n19-1423`, open: open.details },
      { ic: "spark", name: "Analysis", pv: "Method · confidence 100% · LLM", mt: '<span style="color:var(--color-amber-ink)">1 of 7 out of date</span>', stale: "Citation types: taxonomy changed", open: open.analysis },
      { ic: "activity", name: "Processing", pv: "Ready · nothing queued", open: open.proc },
    ]],
  ];
}

// ---------- Panels ----------
const clamp = (n) => `display:-webkit-box;-webkit-line-clamp:${n};-webkit-box-orient:vertical;overflow:hidden`;
function field(k, html, { clampN = 0, more = false } = {}) {
  return `<div style="padding:9px 0"><div class="caps" style="margin-bottom:3px">${k}</div>
    <div class="rr-sum" style="${clampN ? clamp(clampN) : ""}">${html}</div>${more ? `<span class="rr-lnk" style="font-size:12.5px">more</span>` : ""}</div>`;
}
export function summaryPanel(p, { upTo = 99, footer = true } = {}) {
  const c = p.summary.content;
  const parts = [];
  const contrib = c.contributions.slice(0, 3).map((x) => `<li><span style="${clamp(2)}">${esc(x)}</span></li>`).join("");
  parts.push(`<div style="padding:4px 0 9px"><div class="caps" style="margin-bottom:3px">Contributions</div>
    <ol class="rr-sum" style="margin:0;padding-left:20px">${contrib}</ol>
    <span class="rr-lnk" style="font-size:12.5px;margin-left:20px">${c.contributions.length - 3} more contributions</span></div>`);
  parts.push(field("Problem", esc(c.problem), { clampN: 3, more: true }));
  parts.push(field("Prior limitations", esc(c.prior_limitations), { clampN: 3, more: true }));
  parts.push(field("Key idea", esc(c.key_idea)));
  parts.push(field("Approach", esc(c.approach), { clampN: 3, more: true }));
  const ev = c.evaluation;
  parts.push(`<div style="padding:9px 0"><div class="caps" style="margin-bottom:5px">Evaluation</div>
    <div class="rr-sum" style="font-size:15px;line-height:23px">
      <div style="${clamp(1)}"><span class="sub">Metrics</span>${esc(ev.metrics.join("; "))}</div>
      <div style="${clamp(1)}"><span class="sub">Datasets</span>${esc(ev.datasets.join("; "))}</div>
      <div style="${clamp(1)}"><span class="sub">Baselines</span>${esc(ev.baselines.join("; "))}</div></div></div>`);
  parts.push(field("Results", esc(c.results), { clampN: 3, more: true }));
  parts.push(field("Limitations", esc(c.limitations), { clampN: 3, more: true }));
  parts.push(field("Code availability", `<span class="rr-lnk" style="font-family:var(--font-sans);font-size:14px">${esc(c.code_availability.replace("https://", ""))}</span>`));
  const foot = footer
    ? `<div class="rr-panel-foot"><span>Method paper fields · LLM summary · model anthropic/claude-sonnet-4 · prompt summarize v3</span><span class="sp"></span><span class="rr-lnk">Expand all</span><span class="rr-btn sm quiet" style="color:var(--color-ink-2)">${icon("chevR", "s12")}<span style="transform:none">Collapse</span></span></div>`
    : "";
  return `<div class="rr-panel" style="padding:0 24px 18px 48px">${parts.slice(0, upTo).join("")}${foot}</div>`;
}

export function refRowsFreehand() {
  const R = freehand.references_sample;
  const U = freehandUnresolved;
  const res = (r, { card = false } = {}) => {
    const types = r.citation_types.map(citeChip).join("");
    return `<div class="rr-ref"><div style="min-width:0"><div class="rt">${esc(r.title)}</div>
      <div class="rm">${r.year} · <a>In library</a> · <span style="display:inline-flex;align-items:center;gap:4px;vertical-align:-2px${card ? ";color:var(--color-accent-text)" : ""}">${icon("quote", "s12")}1 context</span></div></div>
      <div class="rr">${types}</div></div>`;
  };
  const stub = (r) => {
    const types = r.citation_types.map(citeChip).join("");
    return `<div class="rr-ref"><div style="min-width:0"><div class="rt">${esc(r.title)}</div>
      <div class="rm">${r.year} · Not in library · <span style="display:inline-flex;align-items:center;gap:4px;vertical-align:-2px">${icon("quote", "s12")}1 context</span></div></div>
      <div class="rr">${types}</div></div>`;
  };
  const unres = (u, { raw = false } = {}) => `<div class="rr-ref unres${raw ? " raw" : ""}"><div style="min-width:0"><div class="rt">${esc(u.raw_title)}</div>
      <div class="rm">${esc(u.raw_authors)} · ${u.raw_year}${u.raw_venue ? " · " + esc(u.raw_venue) : ""} · <a>${u.raw_url ? "Open link" : "Search Scholar"}</a> · <a>${raw ? "Hide raw" : "Show raw"}</a></div>
      ${raw ? `<div class="rr-rawbox">${esc(u.raw)}</div>` : ""}</div>
      <div class="rr"><span class="rr-tag" title="Not found in Semantic Scholar or Crossref">unresolved</span></div></div>`;
  return { res, stub, unres, R, U };
}

export function refsPanel({ card = true, order = null } = {}) {
  const { res, stub, unres, R, U } = refRowsFreehand();
  const seg = `<span class="rr-seg"><span class="on">All <span class="n">30</span></span><span>Background <span class="n">14</span></span><span>Uses data <span class="n">4</span></span><span>Compares <span class="n">3</span></span><span>Unresolved <span class="n">9</span></span></span>`;
  const rows = (order ? order({ res, stub, unres, R, U }) : [
    unres(U[0], { raw: true }),
    res(R[2], { card }),
    res(R[4]),
    stub(R[16]),
    unres(U[1]),
    unres(U[2]),
  ]).join("");
  return `<div class="rr-panel wide" style="padding:2px 20px 0 20px;position:relative">
    <div class="rr-refbar">${seg}<span class="sp"></span><span class="rr-btn sm icon quiet" title="Sort: reference order, year, type">${icon("sort", "s14")}</span></div>
    ${rows}
    <div class="rr-showall">Show all 30<span style="color:var(--color-ink-2);font-weight:400">· virtualized, 56 px rows</span></div>
    <div class="rr-panel-foot" style="margin:0 0 0;padding:12px 0 14px"><span>${icon("search", "s14")}</span><span class="rr-lnk">Search papers citing this</span><span class="sp"></span><span>Citation types by LLM · click a chip to override</span></div>
  </div>`;
}

export function freehandGroups(open = {}, panels = {}) {
  return [
    ["Reading", [
      { ic: "sum", name: "Summary", pv: esc(freehand.summary.content.key_idea), pvSerif: true, mt: "8 fields · 5 contributions", open: open.summary, panel: panels.summary },
      { ic: "abstract", name: "Abstract", pv: esc(freehand.abstract), pvSerif: true, open: open.abstract },
      { ic: "out", name: "References", pv: "21 resolved · 9 unresolved", mt: "30", open: open.refs, panel: panels.refs, openPv: "" },
      { ic: "in", name: "Cited by", pv: "No paper in this library cites it yet", mt: "0", open: open.citedby },
    ]],
    ["Yours", [
      { ic: "note", name: "Notes", pv: "“Revisit the ablations before citing the average gain.”", open: open.notes },
      { ic: "highlight", name: "Annotations", pv: "5 highlights, 2 notes · pages 1, 2 and 6", mt: "7", open: open.ann },
    ]],
    ["Record", [
      { ic: "link", name: "Links & files", pv: "PDF · arXiv · Semantic Scholar · code repository", open: open.links, panel: panels.links },
      { ic: "info", name: "Details", pv: `<span class="mono" style="font-size:12.5px">zeng2026freehand</span> · arXiv 2612.02442 · Seed, added 5 Dec`, open: open.details, panel: panels.details },
      { ic: "spark", name: "Analysis", pv: "Method · confidence 90% · LLM", mt: "All outputs current", open: open.analysis, panel: panels.analysis },
      { ic: "activity", name: "Processing", pv: "Ready · exploring 9 references", open: open.proc, panel: panels.proc },
    ]],
  ];
}

export function groupsHtml(groups, { gapTop = 28 } = {}) {
  return groups.map(([t, rows], i) => stackGroup(t, rows).replace('class="rr-stack-h"', `class="rr-stack-h" style="margin-top:${i === 0 ? gapTop : 24}px"`)).join("");
}

// ---------- Record panels (used on narrow slide and Activity inset) ----------
export function analysisPanel(p) {
  const outs = [["Paper type", "current"], ["Summary", "current"], ["Labels", "current"], ["Citation types", "current"], ["Artifacts", "current"], ["Embeddings", "current"], ["Reference checks", "current"]];
  return `<div class="rr-panel" style="padding:2px 20px 16px 48px;font-size:13.5px;line-height:20px">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">${typeTag(p.classification.primary)}<span class="muted">confidence ${Math.round(p.classification.confidence * 100)}% · by LLM · from full text</span>
      <span style="margin-left:auto" class="rr-pill" >Override type${icon("chevD", "s12")}</span></div>
    <p class="serif" style="font-size:14.5px;line-height:22px;margin-top:8px;color:var(--color-ink-2)">${esc(p.classification.rationale)}</p>
    <div style="display:grid;grid-template-columns:repeat(4,auto);gap:6px 16px;margin-top:12px;font-size:12.5px;color:var(--color-ink-2);justify-content:start">
      ${outs.map(([n]) => `<span style="display:inline-flex;align-items:center;gap:6px">${icon("check", "s12")}${n}</span>`).join("")}</div>
    <div class="rr-panel-foot"><span>7 of 7 outputs current · analyzed 5 Dec, 14:12</span><span class="sp"></span><span class="rr-btn sm">${icon("refresh", "s14")}Re-run analysis</span></div>
  </div>`;
}
export function detailsPanel(p) {
  const kv = (k, v, src = "") => `<div style="display:grid;grid-template-columns:120px 1fr auto;gap:12px;padding:5px 0;border-top:1px solid var(--color-line)"><span class="muted">${k}</span><span>${v}</span><span class="muted" style="font-size:12px">${src}</span></div>`;
  return `<div class="rr-panel" style="padding:2px 20px 14px 48px;font-size:13.5px;line-height:20px">
    ${kv("Citation key", `<span class="mono">${p.citation_key}</span> <span class="rr-lnk" style="font-size:12.5px">Copy</span>`)}
    ${kv("Year · date", `${p.year} · 2 Dec 2026`, "arXiv")}
    ${kv("Venue", p.venue ? esc(p.venue) : '<span class="muted">Not reported</span>', "Semantic Scholar")}
    ${kv("Identifiers", `arXiv <span class="rr-lnk">${p.arxiv_id}</span>${p.doi ? ` · DOI <span class="rr-lnk">${p.doi}</span>` : ""} · <span class="rr-lnk">Semantic Scholar</span>`)}
    ${kv("Origin", p.is_seed ? "Seed (added by you)" : "Explored · depth 1 · from Freehand")}
    ${kv("Status", `Ready · PDF found`)}
    ${kv("Added · updated", `5 Dec 2026, 09:41 · 5 Dec 2026, 14:12`)}
  </div>`;
}
