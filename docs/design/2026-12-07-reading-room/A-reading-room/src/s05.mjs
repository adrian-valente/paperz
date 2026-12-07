import { slide, pin, icon, NEW } from "./kit.mjs";
import { freehand, essentials, freehandGroups, summaryPanel, refsPanel, stackRow, esc } from "./paper.mjs";
import { clip } from "../../_shared/sample.mjs";

function crop({ x, w, h, caption, inner }) {
  return `<div class="win theme-light" style="left:${x}px;top:0;width:${w}px;height:${h}px">
    <div class="rr-app" style="display:block">
      <div style="position:absolute;left:0;right:0;top:0;height:30px;display:flex;align-items:center;gap:8px;padding:0 14px;background:var(--color-sidebar);border-bottom:1px solid var(--color-line);font-size:12px;color:var(--color-ink-2);z-index:30">${icon("sidebar", "s14")}<span>Content area of the desktop window · ${caption}</span></div>
      <div style="position:absolute;inset:30px 0 0 0;overflow:hidden">${inner}</div></div></div>`;
}

export function s05() {
  const G = freehandGroups({ summary: true, refs: true }, {
    summary: summaryPanel(freehand),
    refs: refsPanel({ order: ({ res, stub, unres, R, U }) => [unres(U[0], { raw: true }), stub(R[5]), res(R[4]), res(R[2], { card: true })] }),
  });
  const reading = G[0][1];
  const page1 = `<div class="rr-col" style="padding-top:20px">
      <div class="rr-stack-h" style="margin-top:0"><span class="caps">Reading</span></div>
      <div class="rr-stack">${stackRow(reading[0])}${stackRow(reading[1])}</div>
    </div>`;
  const groups2 = G.slice(1).map(([t, rows]) => `<div class="rr-stack-h" style="margin-top:22px"><span class="caps">${t}</span></div><div class="rr-stack">${rows.map((r) => stackRow({ ...r, style: "height:48px" })).join("")}</div>`).join("");
  const page2 = `<div class="rr-col">
      <div class="rr-stack" style="border-top-left-radius:0;border-top-right-radius:0;overflow:visible">
        <div style="position:relative;z-index:2;background:var(--color-surface);box-shadow:0 1px 0 var(--color-line), 0 6px 12px -8px rgba(38,34,29,.18)">${stackRow({ ...reading[2], panel: null, mt: '<span class="rr-lnk" style="font-size:12.5px">Collapse</span><span>30</span>' })}</div>
        ${reading[2].panel}${stackRow(reading[3])}</div>
      ${groups2}
    </div>`;
  const R = freehand.references_sample[2];
  const card = `<div class="rr-card theme-light" style="right:30px;top:236px;width:372px">
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px"><span class="caps">Cited in Experiments</span><span style="flex:1"></span><span class="rr-lnk" style="font-size:12.5px;display:inline-flex;align-items:center;gap:2px">Read at p. 6 ${icon("chevR", "s12")}</span></div>
    <q>${esc(clip(R.context.replace(/\s+/g, " "), 150))}</q>
    <div style="display:flex;align-items:center;gap:8px;margin-top:10px;padding-top:10px;border-top:1px solid var(--color-line)"><span class="rr-cite c-uses_data">Uses data</span><span class="muted" style="font-size:12px">by LLM</span><span style="flex:1"></span><span class="rr-lnk" style="font-size:12.5px">Change type</span></div>
  </div>`;
  const W = 744, H = 730;
  const notes = [
    [1, "A3 · Unfold in place", "The row stays put, its chevron turns, the preview gives way to content; rows below slide down by transform (FLIP, 240 ms)."],
    [2, "Contributions first, long fields clamped", "Then the method fields in schema order. Fields over three lines end in “more”; the footer has Expand all, the model, prompt and Collapse."],
    [3, "Pinned header while open", "Scrolling inside an open section pins its row at the top, so Collapse is always one click away (Esc works too)."],
    [4, "Type filter + Unresolved 9", "A segmented control filters by citation type; Unresolved is a segment. Lists show the first rows, then Show all 30 (virtualized, 56 px rows)."],
    [5, "Unresolved, honestly", "Italic raw title, an “unresolved” tag (not found in Semantic Scholar or Crossref), Open link or Search Scholar, Show raw for the full string."],
    [6, "Context card", "The quote mark opens the citing sentence with its section and a page link into the reader (sentence flashed), the type and Change type."],
  ];
  const body = `
  ${crop({ x: 0, w: W, h: H, caption: "scrolled to Summary", inner: `<div style="padding:0 22px">${page1}</div>` })}
  ${crop({ x: W + 16, w: W, h: H, caption: "scrolled to References", inner: `<div style="padding:0 22px">${page2}</div>${card}` })}
  ${pin(1, 6, 60)}
  ${pin(2, 6, 120)}
  ${pin(3, 766, 40)}
  ${pin(4, 766, 100)}
  ${pin(5, 766, 160)}
  ${pin(6, 1462, 252)}
  <div class="ax" style="left:0;top:748px;width:1504px;display:grid;grid-template-columns:repeat(3,1fr);column-gap:28px;row-gap:12px">
    ${notes.map(([n, h, p]) => `<div class="note"><span class="n">${n}</span><div><h4>${h}</h4><p>${p}</p></div></div>`).join("")}
  </div>`;
  return slide({
    num: 5, title: "Paper page — Freehand, sections unfolded",
    sub: "Two scroll positions of one page: Summary and References open in place, everything else still one line.",
    body,
    foot: "Real Freehand data. Unresolved rows are illustrative raw strings; segment counts, page number and model id are illustrative.",
  });
}
