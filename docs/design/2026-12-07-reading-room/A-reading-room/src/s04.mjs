import { slide, win, pin, rail, sidebar, topbar, crumb, icon, NEW } from "./kit.mjs";
import { bert, essentials, bertGroups, groupsHtml } from "./paper.mjs";

export function bertPage({ open = {}, side = true } = {}) {
  return `${side ? sidebar({ active: "all", open: [] }) : ""}
  <div class="rr-main">
    ${topbar(crumb("All papers"), `<span class="rr-btn quiet sm">${icon("chevUD", "s14")}<span>Previous / next in list</span><span class="rr-kbd" style="margin-left:4px">J</span><span class="rr-kbd">K</span></span>`)}
    <div class="rr-page" style="top:52px"><div class="rr-col" style="padding-top:12px">
      ${essentials(bert, { venue: "North American Chapter of the Association for Computational Linguistics" })}
      ${groupsHtml(bertGroups(open))}
      <div style="height:40px"></div>
    </div></div>
  </div>`;
}

export function s04() {
  const below = groupsHtml(bertGroups().slice(1), { gapTop: 0 });
  const thumb = `<div style="margin-top:auto">
    <div class="rail-h" style="margin-bottom:8px">Below the fold · rest of the stack at 50%</div>
    <div class="theme-light" style="position:relative;width:310px;height:218px;overflow:hidden;border-radius:12px;padding:0 0 0 0;background:var(--color-bg);box-shadow:0 0 0 1px var(--deck-line)">
      <div style="zoom:.5;width:620px;padding:4px 0 0 0;font-family:var(--font-sans);font-size:15px;line-height:22px;color:var(--color-ink)">${below}</div>
      <span class="pin" style="left:68px;top:141px;position:absolute">6</span>
    </div></div>`;
  const body = `
  ${win({ w: 1160, h: 876, inner: bertPage() })}
  ${pin(1, 300, 76)}
  ${pin(2, 300, 214)}
  ${pin(3, 690, 214)}
  ${pin(4, 254, 282)}
  ${pin(5, 300, 600)}
  ${pin(7, 1066, 52)}
  ${rail([
    [1, "A2 · Essentials header", "Type, year and venue as one quiet eyebrow, the serif title, three authors. “+3” expands inline to all six exactly as stored (J. Devlin and Jacob Devlin both kept)."],
    [2, "One action row", "Read is the only filled button. Graph opens the ego graph, Note unfolds Notes. More holds Reprocess (all or one step), Upload PDF, Copy citation key, external pages."],
    [3, "A4 · Quiet status", "BERT is ready and nothing is queued, so there is no status line. It appears under the actions only while something runs, waits or fails."],
    [4, "TL;DR in the lead", "19 px serif, the paragraph to read first. BERT has no labels yet: the row says so and offers + Add."],
    [5, "A3 · Disclosure stack", "Ten rows in three groups (Reading, Yours, Record), each with a live preview or count, so most questions are answered without opening anything."],
    [6, "One amber dot", "Staleness sits on the one row it affects: Analysis, citation types out of date after a taxonomy change."],
    [7, "Previous / next " + NEW, "J / K step through the list you came from."],
  ], { gap: 11, after: thumb })}
  `;
  return slide({
    num: 4, title: "Paper page — BERT, default state",
    sub: "What it is, who wrote it, Read, the TL;DR and its labels. The rest is ten one-line rows.",
    body,
    foot: "Real BERT data. Annotation count and the stale analysis output are illustrative.",
  });
}
