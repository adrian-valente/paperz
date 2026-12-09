import { slide, win, pin, sidebar, topbar, crumb, icon, ring, NEW } from "./kit.mjs";
import { freehand, essentials, statusLine, freehandGroups, groupsHtml, esc } from "./paper.mjs";
import { library, authorsLine } from "./lib.mjs";

export function s13() {
  // Left: Freehand at 720 px, light.
  const status = statusLine(`${ring(0.4, 14)}<b>Exploring references</b><span>· 2 running, 7 queued</span><span class="lnk">Activity ›</span>`);
  const G = freehandGroups();
  const left = `<div class="rr-main">
    ${topbar(`<span class="rr-btn sm icon">${icon("sidebar", "s14")}</span>${crumb("All papers")}`, `<span class="rr-search" style="margin:0;width:150px;height:30px">${icon("search", "s14")}<span>Search</span><span class="k-hint">/</span></span>`)}
    <div class="rr-page" style="top:52px"><div class="rr-col" style="width:auto;padding:4px 32px 0">
      ${essentials(freehand, { status, tldrMargin: false, compactTldr: true }).replace('class="rr-title"', 'class="rr-title" style="font-size:28px;line-height:34px"')}
      ${groupsHtml(G.slice(0, 1), { gapTop: 24 })}
    </div></div></div>`;
  // Right: Needs PDF page, dark, drawer open + user menu.
  const np = library.filter((r) => r.status === "needs_pdf").sort((a, b) => b.n_cited_by - a.n_cited_by).slice(0, 7);
  const searched = ["2 days ago", "2 days ago", "2 days ago", "3 days ago", "2 days ago", "2 days ago", "2 days ago"];
  const rows = np.map((r, i) => `<div class="rr-nprow"><div style="min-width:0"><div class="tt">${esc(r.title)}</div>
      <div class="mt">${esc(r.authors3[0])} · ${r.year} · cited by ${r.n_cited_by} in library · searched ${searched[i]}</div></div>
      <div style="display:flex;gap:6px"><span class="rr-btn sm">${icon("upload", "s14")}Upload PDF</span><span class="rr-btn sm icon">${icon("refresh", "s14")}</span></div></div>`).join("");
  const menu = `<div class="rr-pop" style="left:16px;bottom:112px;width:240px;z-index:40">
    <div style="padding:8px 10px 10px"><div style="font-weight:600;font-size:13.5px">Jane Doe</div><div class="muted" style="font-size:12px">Admin</div></div>
    <div class="rr-msep"></div>
    <div class="rr-mi">${icon("user", "s14")}Account</div>
    <div class="rr-mi">${icon("gear", "s14")}Settings and admin</div>
    <div style="padding:6px 10px 8px"><div class="muted" style="font-size:12px;margin-bottom:6px">Appearance</div>
      <span class="rr-seg" style="display:flex"><span style="flex:1;justify-content:center">${icon("sun", "s12")}Light</span><span style="flex:1;justify-content:center">${icon("moon", "s12")}Dark</span><span class="on" style="flex:1;justify-content:center">${icon("auto", "s12")}Auto</span></span></div>
    <div class="rr-msep"></div>
    <div class="rr-mi">${icon("logout", "s14")}Log out</div>
  </div>`;
  const right = `<div class="rr-main">
    ${topbar(`<span class="rr-btn sm icon pressed">${icon("sidebar", "s14")}</span>`, "")}
    <div class="rr-page" style="top:52px"><div style="padding:0 28px">
      <div class="rr-ph" style="padding:4px 0 14px"><div><h1>Needs PDF</h1><div class="muted" style="font-size:13px;margin-top:2px">37 papers without a PDF</div></div><span class="sp"></span><span class="rr-btn">${icon("refresh", "s14")}Search all again</span></div>
      ${rows}
    </div></div>
    <div class="rr-scrim"></div>
    <div class="rr-drawer">${sidebar({ active: "needs", open: [] })}</div>
    ${menu}
  </div>`;
  const W = 720, H = 730;
  const notes = [
    [1, "Drawer under 900 px", "The sidebar leaves; a button (or ⌘\\) brings it back over a scrim. Picking a place closes it. 900–1200 px: the 56 px rail."],
    [2, "The column simply fits", "One column was always the layout, so nothing moves to a new place: side padding drops to 32 px, the title to 28 px."],
    [3, "A4 status line", "Still one line; it truncates rather than wraps, and its link opens Activity (or the Processing row)."],
    [4, "Needs PDF", "Most cited first; each row keeps Upload PDF and Re-search; Search all again confirms with the count and the cost of analysis."],
    [5, "G4 user menu · A11 " + NEW, "Name and role, Account, Settings and admin, Appearance (Light, Dark, Auto), Log out."],
  ];
  const body = `
  ${win({ x: 0, y: 0, w: W, h: H, inner: left })}
  ${win({ x: W + 64, y: 0, w: W, h: H, theme: "dark", inner: right })}
  ${pin(1, W + 64 + 252, 40)}
  ${pin(2, 4, 120)}
  ${pin(3, 4, 236)}
  ${pin(4, W + W + 40, 70)}
  ${pin(5, W + 64 + 248, 500)}
  <div class="ax" style="left:0;top:${H + 22}px;width:1504px;display:grid;grid-template-columns:repeat(5,1fr);column-gap:22px">
    ${notes.map(([n, h, p]) => `<div class="note"><span class="n">${n}</span><div><h4>${h}</h4><p>${p}</p></div></div>`).join("")}
  </div>`;
  return slide({
    num: 13, title: "Narrow window — half a laptop screen (720 px)",
    sub: "Left: Freehand, light, sidebar folded into a button. Right: Needs PDF, dark, with the drawer and the user menu open.",
    body,
    foot: "Real Freehand and needs-PDF rows. Queue numbers, search times and the 37 count are illustrative.",
  });
}
