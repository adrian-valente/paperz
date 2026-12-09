import { slide, win, pin, sidebar, icon, ring, NEW } from "./kit.mjs";
import { freehand, freehandUnresolved, esc } from "../../_shared/sample.mjs";

export function settingsList() {
  const r = (ic, n, p) => `<div class="r">${icon(ic)}<span>${n}</span><span class="p">${p}</span>${icon("chevR", "s12")}</div>`;
  return `
    <div class="caps" style="padding:0 14px 8px">You</div>
    <div class="rr-set">
      ${r("user", "Account", "Jane Doe · admin · since 3 Mar 2026")}
      ${r("key", "API tokens", "2 active · browser extension")}
      <div class="r">${icon("sun")}<span>Appearance</span><span class="rr-seg" style="justify-self:start"><span>Light</span><span class="on">Dark</span><span>Auto</span></span><span></span></div>
    </div>
    <div class="caps" style="padding:20px 14px 8px;display:flex;gap:8px;align-items:center">Library admin <span class="rr-tag" style="height:18px;font-size:10px;text-transform:none;letter-spacing:0">admins only</span></div>
    <div class="rr-set">
      ${r("tree", "Taxonomy", "Paper types v3 · citation types v2")}
      ${r("prompt", "Prompts", "9 tasks · summarize v3 active")}
      ${r("cpu", "Models", "LiteLLM id per task · 1 warning")}
      ${r("chart", "Usage", "$12.40 this month · by task, model, day")}
      ${r("pool", "Label pools", "3 pools · 111 labels · review status")}
      ${r("refresh", "Bulk reprocess", "Filter, estimate, confirm")}
      ${r("users", "Users and invites", "1 user · 1 invite pending")}
    </div>`;
}

export function s10() {
  const up = [
    [freehand.references_sample[3].title, "Explore", "d1", "Freehand · 09:41"],
    [freehand.references_sample[13].title, "Explore", "d1", "Freehand · 09:41"],
    [freehand.references_sample[8].title, "Explore", "d1", "Freehand · 09:41"],
    [freehand.references_sample[6].title, "Explore", "d1", "Freehand · 09:41"],
  ];
  const qrow = ([t, k, d, by]) => `<div class="rr-qrow"><span class="t">${esc(t)}</span><span class="m">${k} · queued</span><span class="m">depth ${d.slice(1)}</span><span class="m" style="text-align:right">${by}</span></div>`;
  const fail = freehandUnresolved[3];
  const failed = `<div class="rr-qrow" style="grid-template-columns:1fr auto;height:auto;padding:10px 0">
    <span style="min-width:0"><span class="t" style="display:block;font-style:italic">${esc(fail.raw_title)}</span>
    <span class="m" style="color:var(--color-danger);white-space:normal">Resolve failed: not found in Semantic Scholar or Crossref · attempt 3 of 3</span></span>
    <span style="display:flex;gap:6px"><span class="rr-btn sm">${icon("refresh", "s14")}Retry</span><span class="rr-btn sm quiet icon">${icon("drop", "s14")}</span></span></div>`;
  const menu = `<div class="rr-pop" style="left:12px;bottom:66px;width:240px">
    <div style="padding:8px 10px 10px"><div style="font-weight:600;font-size:13.5px">Jane Doe</div><div class="muted" style="font-size:12px">admin · jane@…</div></div>
    <div class="rr-msep"></div>
    <div class="rr-mi">${icon("user", "s14")}Account</div>
    <div class="rr-mi">${icon("gear", "s14")}Settings and admin</div>
    <div style="padding:6px 10px"><div class="muted" style="font-size:12px;margin-bottom:6px">Appearance</div>
      <span class="rr-seg" style="display:flex"><span style="flex:1;justify-content:center">${icon("sun", "s12")}Light</span><span style="flex:1;justify-content:center">${icon("moon", "s12")}Dark</span><span class="on" style="flex:1;justify-content:center">${icon("auto", "s12")}Auto</span></span></div>
    <div class="rr-msep"></div>
    <div class="rr-mi">${icon("logout", "s14")}Log out</div>
  </div>`;
  const app = `${sidebar({ active: "activity", open: [] })}
  <div class="rr-main">
    <div class="rr-page"><div class="rr-col" style="width:680px;padding-top:22px">
      <div class="rr-ph" style="padding:0 0 14px"><h1>Activity</h1><span class="cnt">Running · 2 now, 12 up next</span><span class="sp"></span><span class="rr-btn">${icon("pause", "s14")}Pause queue</span></div>
      <div class="rr-now">
        <div style="display:flex;align-items:center;gap:10px"><span class="caps">Now</span>${ring(0.45, 14)}<span class="muted" style="font-size:12.5px">Analyze · summarize, step 2 of 7</span><span style="flex:1"></span><span class="tnum" style="font-size:13px;font-weight:600">1:42</span></div>
        <div class="serif" style="font-size:18px;line-height:24px;font-weight:600;margin-top:8px">SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering</div>
        <div class="muted" style="font-size:12.5px;margin-top:2px">Explored from Freehand · depth 1 · priority normal · started 10:02</div>
        <div class="rr-track">
          <div class="st done"><i></i>Resolve</div><div class="st done"><i></i>Find PDF</div><div class="st done"><i></i>Parse</div><div class="st cur"><i></i>Analyze</div><div class="st"><i></i>Explore</div>
        </div>
        <div style="display:flex;align-items:center;gap:10px;margin-top:14px;padding-top:12px;border-top:1px solid var(--color-line);font-size:13px">
          ${ring(0.2, 12)}<span class="serif" style="font-size:14.5px">OpenHands: An Open Platform for AI Software Developers…</span><span class="muted" style="font-size:12.5px">Find PDF · 0:21</span></div>
      </div>
      <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:18px 4px 4px">
        <div class="rr-stat"><b>12</b><span>up next · 9 at depth 1</span></div>
        <div class="rr-stat"><b>≈ 18 min</b><span>until the queue is empty</span></div>
        <div class="rr-stat"><b>≈ $1.90</b><span>LLM cost remaining</span></div>
        <div class="rr-stat"><b>2</b><span>running at once</span></div>
      </div>
      <div style="display:flex;align-items:baseline;gap:10px;margin-top:20px"><span style="font-weight:600;font-size:14px">Up next</span><span class="muted" style="font-size:12.5px">hover a row for Run next · Drop</span></div>
      <div style="margin-top:6px">${up.map(qrow).join("")}${failed}</div>
      <div style="display:flex;align-items:baseline;gap:10px;margin-top:18px"><span style="font-weight:600;font-size:14px">Exploration runs</span></div>
      <div style="display:grid;grid-template-columns:200px 1fr 150px auto;align-items:center;column-gap:14px;height:44px;border-top:1px solid var(--color-line);margin-top:6px;font-size:13px">
        <span class="serif" style="font-size:15px">Freehand</span><span class="rr-bar"><i style="width:70%"></i></span><span class="muted">21 of 30 references</span><span style="display:flex;gap:4px"><span class="rr-btn sm quiet icon">${icon("pause", "s14")}</span><span class="rr-btn sm quiet icon">${icon("x", "s14")}</span></span></div>
      <div style="display:flex;align-items:center;gap:8px;margin-top:12px;font-size:12.5px;color:var(--color-amber-ink)"><span class="rr-dot-amber"></span>Paused source: Unpaywall (rate limited) · retries in 4 min</div>
    </div></div>
  </div>`;
  const settingsWin = `<div class="win theme-dark" style="left:1016px;top:0;width:488px;height:562px">
    <div class="rr-app" style="display:block">
      <div style="position:absolute;left:0;right:0;top:0;height:30px;display:flex;align-items:center;gap:8px;padding:0 14px;background:var(--color-sidebar);border-bottom:1px solid var(--color-line);font-size:12px;color:var(--color-ink-2)">${icon("gear", "s14")}<span>Settings · sidebar › Settings (dark mode)</span></div>
      <div style="position:absolute;inset:30px 0 0 0;padding:18px 20px">
        <div class="serif" style="font-size:24px;font-weight:600;margin:0 0 16px 2px">Settings</div>
        ${settingsList()}
      </div></div></div>`;
  const notes = [
    [1, "A10 · Step track", "Running item as five steps, current sub-step, elapsed time; the second worker below."],
    [2, "Four numbers, not a table", "Up next, time to empty, LLM cost left, concurrency; counts by state and depth on click."],
    [3, "Up next, failures inline", "Run next and Drop on hover or focus; failures show the error and Retry in place."],
    [4, "Admin as Settings", "Two short lists: You, and Library admin (admins only). Any admin tool: 2 clicks."],
    [5, "A11 · Appearance " + NEW, "Light, Dark or Auto, here and in the user menu (slide 13)."],
  ];
  const body = `
  ${win({ w: 1000, h: 876, inner: app })}
  ${settingsWin}
  ${pin(1, 980, 172)}
  ${pin(2, 980, 382)}
  ${pin(3, 980, 470)}
  ${pin(4, 1478, 238)}
  ${pin(5, 1478, 191)}
  ${pin(6, 980, 696)}
  <div class="ax" style="left:1016px;top:584px;width:488px;display:grid;grid-template-columns:1fr 1fr;column-gap:18px;row-gap:10px">
    ${notes.map(([n, h, p]) => `<div class="note"><span class="n">${n}</span><div><h4>${h}</h4><p>${p}</p></div></div>`).join("")}
    <div class="note"><span class="n">6</span><div><h4>Runs and sources</h4><p>One row per exploration run (pause, cancel); paused sources as one amber line.</p></div></div>
  </div>`;
  return slide({
    num: 10, title: "Activity and the way into admin",
    sub: "The queue as one calm page with what is running now; administration is a second list inside Settings.",
    body,
    foot: "Running items, queue numbers, costs and the failing item are illustrative and use real Freehand references (the unresolved one is an illustrative raw string).",
  });
}
