import { slide, win, pin, rail, sidebar, icon, typeTag, NEW } from "./kit.mjs";
import { freehand, esc } from "./paper.mjs";

const hl = (s) => esc(s).replace(/(harness(?:es)?)/gi, '<mark class="m">$1</mark>');

export function s07() {
  const R = freehand.references_sample;
  const ctx = (i) => R[i].context.replace(/\s+/g, " ").trim();
  const mb = (t, m) => `<span class="rr-mb">${t ? "Text" : ""}${t && m ? " + " : ""}${m ? "Meaning" : ""}</span>`;
  const stubRes = (i, t, m) => `<div class="rr-res" style="padding:14px 0 12px">
      <div class="tt" style="font-size:17px;line-height:23px;font-weight:500">${hl(R[i].title)}</div>
      <div class="mt"><span>${R[i].year}</span><span class="sep">·</span><span>Reference of Freehand, not in your library</span><span class="sep">·</span>${mb(t, m)}</div></div>`;
  const results = `
    <div class="rr-res" style="padding-top:20px">
      <div style="display:flex;align-items:center;gap:12px"><div class="tt">Freehand: The Bitter Lesson Comes to Agent <mark class="m">Harnesses</mark></div><span style="flex:1"></span>${mb(true, true)}</div>
      <div class="mt"><span>Ze-Zi Zeng, Yu-Ke Zhao, Mu-Zhao Tian et al.</span><span class="sep">·</span><span>2026</span><span class="sep">·</span>${typeTag("Method / tool / algorithm")}<span class="sep">·</span><span>Agent Harness, Minimal Agent Harnesses</span></div>
      <div class="rr-pass"><q>${hl(ctx(6))}</q><span class="pg">p. 2 ${icon("chevR", "s12")}</span></div>
      <div class="rr-pass"><q>${hl(ctx(1).slice(0, 172))}…</q><span class="pg">p. 2 ${icon("chevR", "s12")}</span></div>
      <div class="rr-pass ann"><q>We introduce Freehand, a general-purpose <mark class="m">harness</mark> built on one rule: give the model a shell, its own memory, and a meter</q><span class="pg">p. 1 ${icon("chevR", "s12")}</span>
        <span class="who"><span style="width:8px;height:8px;border-radius:2px;background:var(--color-hl-yellow)"></span>Your highlight · note: “core rule, stated up front”</span></div>
      <div style="margin-top:10px;font-size:12.5px"><span class="rr-lnk">4 more passages</span></div>
    </div>
    ${stubRes(3, true, true)}
    ${stubRes(13, true, false)}
    ${stubRes(10, true, true)}
    ${stubRes(8, true, false)}
    <div class="rr-res" style="padding:16px 0;border-bottom:0"><div class="rr-sk" style="width:62%;height:16px"></div><div class="rr-sk" style="width:38%;height:11px;margin-top:9px"></div></div>`;
  const app = `${sidebar({ active: "search", open: [], searchText: "harness" })}
  <div class="rr-main"><div class="rr-page"><div style="width:760px;margin:0 auto;padding-top:28px">
    <div class="rr-q">${icon("search", "s18")}<span class="t">harness</span><span class="caret"></span><span style="flex:1"></span><span class="rr-btn sm quiet">${icon("x", "s14")}</span></div>
    <div class="rr-qbar"><span><b style="color:var(--color-ink);font-weight:600">23 results</b> · Hybrid · library and references · any year</span><span style="flex:1"></span>
      <span class="rr-btn sm pressed">${icon("sliders", "s14")}Refine${icon("chevD", "s12")}</span></div>
    <div class="rr-refine">
      <span class="k">Match</span><span class="rr-seg" style="justify-self:start"><span class="on">Hybrid</span><span>Text</span><span>Meaning</span></span>
      <span class="k">Scope</span><span style="display:flex;align-items:center;gap:10px"><span class="rr-toggle on"></span>Include references beyond your library <span class="muted">(10,195 papers instead of 452)</span></span>
      <span class="k">Filters</span><span style="display:flex;gap:8px;flex-wrap:wrap"><span class="rr-pill">Type${icon("chevD", "s12")}</span><span class="rr-pill">Label${icon("chevD", "s12")}</span><span class="rr-pill">Year${icon("chevD", "s12")}</span><span class="rr-pill">Status${icon("chevD", "s12")}</span><span class="rr-pill ghost">Syntax: "phrase"  -term  or  prefix*</span></span>
    </div>
    ${results}
  </div></div></div>`;
  const body = `
  ${win({ w: 1160, h: 876, inner: app })}
  ${pin(1, 222, 52)}
  ${pin(2, 1060, 26)}
  ${pin(3, 1050, 100)}
  ${pin(4, 1074, 256)}
  ${pin(5, 264, 330)}
  ${pin(6, 264, 466)}
  ${pin(7, 264, 640)}
  ${rail([
    [1, "One search, everywhere", "The sidebar field mirrors the page query; “/” focuses it from anywhere, ↵ opens results. The query is in the URL."],
    [2, "Query as a headline", "The query sits large in serif, like the title of what you are reading. The × clears; the empty state shows the syntax and recent queries."],
    [3, "A8 · Refine", "Mode, scope and filters fold into one disclosure; its one-line summary (Hybrid · library and references · any year) stays visible when closed."],
    [4, "Matched by", "Each result says how it matched: Text, Meaning or both. When the meaning index is unavailable a quiet line says “Meaning unavailable, showing text matches” instead of an error page."],
    [5, "Passages as quotations", "PDF chunks read as quotes with the match marked; “p. 2 ›” opens the reader at that page and flashes the sentence."],
    [6, "Your annotations match too", "Highlights and notes are passages with their colour and author; the link opens the reader at the annotation."],
    [7, "References beyond the library", "With the scope on, cited-only papers appear with their year and who cites them. Pages load as you scroll; skeleton rows keep their height."],
  ], { gap: 12 })}
  `;
  return slide({
    num: 7, title: "Search — “harness”",
    sub: "Results read like a reading list; passages read like quotations; everything technical is behind Refine.",
    body,
    foot: "Real titles and citation sentences from Freehand. Result count, page numbers and the highlight note are illustrative.",
  });
}
