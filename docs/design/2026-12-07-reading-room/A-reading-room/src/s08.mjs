import { slide, win, pin, rail, railbar, icon, NEW } from "./kit.mjs";
import { bert, esc } from "./paper.mjs";

export function readerPage({ theme = "dark", pageLeft = 96, pageW = 680, notes = true, popover = true, notesLeft = 800 } = {}) {
  const A = bert.abstract.trim();
  const s1 = "BERT is designed to pre-train deep bidirectional representations from unlabeled text by jointly conditioning on both left and right context in all layers.";
  const s3 = "BERT is conceptually simple and empirically powerful.";
  const s4 = "It obtains new state-of-the-art results on eleven natural language processing tasks";
  let html = esc(A);
  html = html.replace(esc(s1), `<span class="hlt h-y" id="h1">${esc(s1)}</span>`)
    .replace(esc(s3), `<span class="hlt sel">${esc(s3)}</span>`)
    .replace(esc(s4), `<span class="hlt h-g">${esc(s4)}</span>`);
  const bars = (n, widths = []) => Array.from({ length: n }, (_, i) => `<div class="bar" style="width:${widths[i] ?? (i % 7 === 6 ? 64 : 100)}%"></div>`).join("");
  const colW = (pageW - 2 * 70 - 24) / 2;
  const page = `<div class="rr-pdf" style="left:${pageLeft}px;top:24px;width:${pageW}px;height:880px">
    <div style="padding:64px 70px 0">
      <div style="text-align:center;font-weight:700;font-size:17.5px;line-height:22px;padding:0 30px">${esc(bert.title)}</div>
      <div style="display:flex;justify-content:center;gap:28px;margin-top:16px;font-size:12.5px">${["Jacob Devlin", "Ming-Wei Chang", "Kenton Lee", "Kristina Toutanova"].map((a) => `<span>${a}</span>`).join("")}</div>
      <div style="width:150px;margin:9px auto 0"><div class="bar" style="height:6px"></div></div>
      <div style="width:330px;margin:0 auto"><div class="bar" style="height:6px"></div></div>
      <div style="display:grid;grid-template-columns:${colW}px ${colW}px;column-gap:24px;margin-top:22px">
        <div>
          <div style="text-align:center;font-weight:700;font-size:12.5px;margin-bottom:8px">Abstract</div>
          <div style="font-size:12px;line-height:14.6px;text-align:justify;hyphens:auto;padding:0 8px">${html}</div>
          <div style="font-weight:700;font-size:12.5px;margin:16px 0 9px">1&nbsp;&nbsp;Introduction</div>
          ${bars(14)}
        </div>
        <div>${bars(9)}<div style="height:8px"></div>${bars(16, { 4: 82 })}<div style="height:8px"></div>${bars(10)}</div>
      </div>
    </div>
  </div>`;
  const tick = (y, c) => `<span style="position:absolute;left:${pageLeft + pageW - 22}px;top:${y}px;width:4px;height:16px;border-radius:2px;background:${c}"></span>
    <span style="position:absolute;left:${pageLeft + pageW}px;top:${y + 8}px;width:${notesLeft - pageLeft - pageW}px;height:1px;background:var(--color-line-strong)"></span>`;
  const mnotes = notes ? `
    ${tick(316, "#d9b54a")}
    <div class="rr-mnote" style="left:${notesLeft}px;top:302px;--hc:var(--color-hl-yellow)">Key claim of the abstract: context from <i>both</i> sides is used in every layer, and the same model is fine-tuned per task.
      <div class="by">Jane · 2 days ago<span style="flex:1"></span>${icon("edit", "s12")}</div></div>
    ${tick(462, "#6fae80")}
    <div class="rr-mnote" style="left:${notesLeft}px;top:448px;--hc:var(--color-hl-green)">Results summary: the full task list and scores for all eleven tasks are in Tables 1 to 3.
      <div class="by">Jane · 2 days ago<span style="flex:1"></span>${icon("edit", "s12")}</div></div>
    <div style="position:absolute;left:${notesLeft}px;top:620px;width:236px;font-size:12px;color:var(--color-ink-2);display:flex;align-items:center;gap:6px">${icon("highlight", "s14")}2 more on page 4 <span class="rr-lnk" style="margin-left:auto">All 4 ›</span></div>` : "";
  const pop = popover ? `<div class="rr-selpop" style="left:${pageLeft + 70}px;top:398px">
      <span class="rr-sw on" style="background:var(--color-hl-yellow)"></span><span class="rr-sw" style="background:var(--color-hl-green)"></span><span class="rr-sw" style="background:var(--color-hl-blue)"></span><span class="rr-sw" style="background:var(--color-hl-pink)"></span><span class="rr-sw" style="background:var(--color-hl-orange)"></span>
      <span style="width:1px;height:20px;background:var(--color-line);margin:0 4px"></span>
      <span class="rr-btn sm quiet" style="color:var(--color-ink)">${icon("highlight", "s14")}Highlight</span>
      <span class="rr-btn sm quiet" style="color:var(--color-ink)">${icon("note", "s14")}Add note</span>
    </div>` : "";
  const bar = `<div class="rr-rbar">
    <span class="rr-btn sm quiet">${icon("chevL", "s14")}<span class="ttl">BERT: Pre-training of Deep Bidirectional Transformers…</span></span>
    <span style="flex:1"></span>
    <span class="rr-btn sm quiet icon" title="Outline">${icon("toc", "s14")}</span>
    <span class="pg"><b>1</b>/ 16</span>
    <span style="flex:1"></span>
    <span class="rr-btn sm quiet icon">${icon("dash", "s14")}</span><span class="tnum" style="color:var(--color-ink-2);font-size:12.5px">114%</span><span class="rr-btn sm quiet icon">${icon("plus", "s14")}</span>
    <span class="rr-btn sm quiet icon" title="Fit width">${icon("fit", "s14")}</span>
    <span style="width:1px;height:18px;background:var(--color-line);margin:0 4px"></span>
    <span class="rr-btn sm pressed">${icon("highlight", "s14")}Margin notes</span>
    <span class="rr-btn sm quiet">${icon("list", "s14")}All 4</span>
  </div>`;
  return `${bar}<div class="rr-viewer">${page}${mnotes}${pop}
    <div style="position:absolute;left:${pageLeft}px;top:920px;width:${pageW}px;height:40px;background:#f4f1ea"></div></div>`;
}

export function s08() {
  const app = `${railbar("all")}<div class="rr-main">${readerPage()}</div>`;
  const body = `
  ${win({ w: 1160, h: 876, theme: "dark", inner: app })}
  ${pin(1, 400, 10)}
  ${pin(2, 652, 10)}
  ${pin(3, 772, 10)}
  ${pin(4, 196, 444)}
  ${pin(5, 1084, 352)}
  ${pin(6, 1100, 690)}
  ${pin(7, 44, 470)}
  ${rail([
    [1, "Thin bar, one way back", "The paper’s title is the back button (R10). The sidebar folds to its rail on entry, so the page gets the width."],
    [2, "Outline and pages", "Outline toggle, current page with jump-to-page (click the number, type, ↵), page count. Deep links: ?page=, ?page=&q=, ?annotation=."],
    [3, "Zoom", "− / + (keys - and +), fit width; zoom stays anchored on the point under the cursor."],
    [4, "Selection popover", "Five colours, Highlight, Add note (Markdown, character counter). Esc cancels. Same popover by keyboard after selecting with Shift + arrows."],
    [5, "A6 · Margin notes " + NEW, "Each highlight’s note sits in the margin at its own height, tied by a hairline and a coloured tick. Click scrolls and flashes; the author can edit colour or note, or delete."],
    [6, "List one click away", "“All 4” opens the per-page annotation list (other readers’ notes read-only, an “On another PDF” group); it replaces the margin, never stacks on it."],
    [7, "Paper stays paper", "In dark mode the page keeps a warm, slightly dimmed paper tone instead of being inverted; only pages ±2 around the view are rendered."],
  ], { gap: 12 })}
  `;
  return slide({
    num: 8, title: "Reader — dark, with margin notes",
    sub: "BERT, page 1. The sidebar folds away, the notes move into the margin, the toolbar stays one thin line.",
    dark: true, body,
    foot: "Page 1 built from BERT’s real title, authors and abstract; lines after the abstract are text-line bars. Notes, times and the page count are illustrative.",
  });
}
