import { slide, win, pin, sidebar, topbar, crumb, icon, typeTag, NEW } from "./kit.mjs";
import { library, esc } from "./lib.mjs";
import { stackRow } from "./paper.mjs";

const LABEL = "Explicit Dynamics";
export const ED = library.filter((r) => r.labels && r.labels.includes(LABEL));
const key = (r) => {
  const last = r.authors3[0].trim().split(/\s+/).pop().toLowerCase().replace(/[^a-z]/g, "");
  const first = r.title.split(/\s+/)[0].toLowerCase().replace(/[^a-z0-9]/g, "");
  return `${last}${r.year}${first}`;
};
const byFirst = (w) => ED.find((r) => r.title.startsWith(w));
const cite = (w, on = false) => {
  const r = byFirst(w);
  const last = r.authors3[0].trim().split(/\s+/).pop();
  return `<span class="cite${on ? " on" : ""}" data-key="${key(r)}">${last} et al., ${r.year}</span>`;
};

export function s09() {
  const ol = byFirst("Selective");
  const article = `<div class="rr-article">
    <h2 style="margin-top:4px">What the label covers</h2>
    <p>Explicit dynamics integrates the equations of motion forward in time without solving a global system at every step, which makes it the workhorse for short, violent events such as crash and impact. The oldest paper here sets out explicit algorithms for the nonlinear dynamics of shells (${cite("Explicit")}), the element family that still dominates vehicle models.</p>
    <h2>Cost and the time step</h2>
    <p>Because the stable time step shrinks with the smallest element, much of the work is about cost. Selective mass scaling adds mass only where it raises the critical step (${cite("Selective", true)}). Recent papers move the whole pipeline onto the GPU (${cite("Design")}) and list what still makes GPU-accelerated nonlinear analysis hard for structural systems (${cite("Challenges")}).</p>
    <h2>Where it is used</h2>
    <p>Crashworthiness design is the main consumer: a survey of design optimization for structural crashworthiness treats explicit simulation as the inner loop of the optimizer (${cite("On design")}).</p>
  </div>`;
  const card = `<div class="rr-card theme-light" style="left:120px;top:541px;width:392px">
    <div style="display:flex;align-items:center;gap:8px;white-space:nowrap">${typeTag(ol.primary_type)}<span class="muted" style="font-size:12px">· ${ol.year}</span><span style="flex:1"></span><span class="rr-tag amber">Needs PDF</span></div>
    <div class="serif" style="font-size:16px;line-height:22px;font-weight:600;margin-top:8px">${esc(ol.title)}</div>
    <div class="muted" style="font-size:12.5px;margin-top:4px">${esc(ol.authors3.join(", "))} +${ol.n_authors - 3} · ${esc(ol.venue)}</div>
    <div style="display:flex;gap:8px;margin-top:12px;align-items:center"><span class="rr-btn sm primary">Open paper</span><span class="rr-btn sm">${icon("upload", "s14")}Upload PDF</span><span style="flex:1"></span><span class="mono" style="font-size:11px;color:var(--color-ink-2)" title="citation key">@${key(ol)}</span></div>
  </div>`;
  const papersRow = stackRow({ ic: "list", name: "Papers", pv: [...ED].sort((x, y) => x.year - y.year).map((r) => `${r.authors3[0].trim().split(/\s+/).pop()} ${r.year}`).join(" · "), mt: String(ED.length) });
  const app = `${sidebar({ active: "label:" + LABEL, open: ["Topics"] })}
  <div class="rr-main">
    ${topbar(crumb("All labels"))}
    <div class="rr-page" style="top:52px"><div class="rr-col" style="width:640px;padding-top:8px">
      <div class="rr-eyebrow"><span class="rr-tag">Topics</span><span>${ED.length} papers</span><span class="sep">·</span><span>created by LLM on 5 Dec</span></div>
      <h1 class="rr-title">${LABEL}</h1>
      <div class="rr-authors" style="margin-top:6px">Also called explicit time integration, explicit FEM</div>
      <div class="rr-actions" style="margin-top:18px">
        <span class="rr-btn soft">${icon("refresh", "s14")}Update now<span style="font-weight:500;opacity:.8">· 2 pending</span></span>
        <span class="rr-btn icon">${icon("more")}</span>
        <span class="sp"></span><span style="font-size:12.5px;color:var(--color-ink-2)">Revision 4 · by LLM · 5 Dec, 14:20</span>
      </div>
      <div style="height:22px"></div>
      ${article}
      <div class="rr-stack" style="margin-top:20px">${papersRow}</div>
    </div></div>
    ${card}
  </div>`;

  // All labels overview (content area crop)
  const lrow = (n, c, by, al) => `<div class="rr-lbrow"><span style="display:flex;gap:8px;align-items:baseline;min-width:0"><span style="white-space:nowrap">${n}</span><span class="al">${al}</span></span><span class="muted tnum" style="font-size:12.5px">${c}</span><span class="rr-tag" style="height:18px;font-size:10px">${by}</span></div>`;
  const overview = `<div class="win theme-light" style="left:1016px;top:0;width:488px;height:500px">
    <div class="rr-app" style="display:block">
      <div style="position:absolute;left:0;right:0;top:0;height:30px;display:flex;align-items:center;gap:8px;padding:0 14px;background:var(--color-sidebar);border-bottom:1px solid var(--color-line);font-size:12px;color:var(--color-ink-2)">${icon("pool", "s14")}<span>All labels · sidebar › All labels</span></div>
      <div style="position:absolute;inset:30px 0 0 0;padding:18px 22px;overflow:hidden">
        <div style="display:flex;align-items:baseline;gap:10px"><span class="serif" style="font-size:24px;font-weight:600">Labels</span><span class="muted" style="font-size:13px">111 in 3 pools</span><span style="flex:1"></span><span class="rr-btn sm">${icon("plus", "s14")}New label</span></div>
        <div class="rr-filter" style="width:100%;margin-top:12px">${icon("search", "s14")}Filter names, aliases, descriptions</div>
        <div class="caps" style="margin:16px 0 6px">Recently created</div>
        <div style="font-size:13px;line-height:19px;display:flex;flex-direction:column;gap:6px">
          <div style="display:flex;gap:8px;align-items:baseline"><span class="rr-dot-amber" style="background:var(--color-accent-text)"></span><span><b style="font-weight:600">Minimal Agent Harnesses</b> <span class="muted">· Methods · by LLM from</span> <span class="rr-lnk">Freehand</span></span></div>
          <div style="display:flex;gap:8px;align-items:baseline"><span class="rr-dot-amber" style="background:var(--color-accent-text)"></span><span><b style="font-weight:600">Explicit Dynamics</b> <span class="muted">· Topics · by LLM from</span> <span class="rr-lnk">Selective mass scaling…</span></span></div>
        </div>
        <div style="display:flex;align-items:center;gap:8px;margin:16px 0 4px"><span class="caps">My labels</span><span class="rr-tag" style="height:18px;font-size:10px">manual</span></div>
        ${lrow("AI Benchmark", 3, "you", "")}
        <div class="caps" style="margin:14px 0 4px">Topics</div>
        ${lrow("Agent Harness", 6, "LLM", "agent scaffold")}
        ${lrow("Explicit Dynamics", 5, "LLM", "explicit time integration")}
        ${lrow("Structural Crashworthiness", 9, "LLM", "crash safety")}
        <div class="caps" style="margin:14px 0 4px">Methods</div>
        ${lrow("Physics Transformer", 4, "LLM", "")}
      </div></div></div>`;
  const notes = [
    [1, "A7 · Review as an article", "The label is a page you read: a serif essay with headings; [@key] citations render as author–year links."],
    [2, "Citation hover cards", "Hover or focus a citation: type, year, status, title, authors, venue, key; Open paper, or fix it (Upload PDF)."],
    [3, "One update button", "“Update now · 2 pending” is the incremental update. More holds Full rebuild (with estimate), Edit (Markdown, preview, newer-version warning), History (diff, Restore), Rename, Merge."],
    [4, "Papers fold below", "One disclosure row; opened: title, type, year, source (LLM / you), confidence, basis."],
    [5, "All labels", "Manual pools first, counts, creator, aliases; filter; recently created labels link the paper that made them."],
  ];
  const body = `
  ${win({ w: 1000, h: 876, inner: app })}
  ${overview}
  ${pin(1, 262, 54)}
  ${pin(2, 712, 530)}
  ${pin(3, 548, 178)}
  ${pin(4, 290, 812)}
  ${pin(5, 1478, 44)}
  <div class="ax" style="left:1016px;top:518px;width:488px;display:flex;flex-direction:column;gap:10px">
    ${notes.map(([n, h, p]) => `<div class="note"><span class="n">${n}</span><div><h4>${h}</h4><p>${p}</p></div></div>`).join("")}
  </div>`;
  return slide({
    num: 9, title: "Labels — a review page you read",
    sub: "“Explicit Dynamics” typeset like an essay, its tools in one menu, its papers one row away; the overview of all labels on the right.",
    body,
    foot: `Real label and its ${ED.length} sample papers; keys follow &lt;firstauthor&gt;&lt;year&gt;&lt;firstword&gt;. Review prose, aliases, counts and cost are illustrative.`,
  });
}
