import { slide } from "./kit.mjs";
import { GROUPS, MAP } from "./map.mjs";

const prefix = (id) => id.match(/^[A-Z]+/)[0];

export function s11() {
  const byG = Object.fromEntries(GROUPS.map(([g]) => [g, MAP.filter(([id]) => prefix(id) === g)]));
  const head = (g, cont = false) => {
    const [, name, from] = GROUPS.find(([k]) => k === g);
    return `<div class="mp-g"><b>${g} · ${name}${cont ? " (cont.)" : ""}</b><span>${from}</span></div>`;
  };
  const row = ([id, item, loc, c]) => `<div class="mp-r"><span class="id">${id}</span><span class="t">${item} <i>→ ${loc}</i></span><span class="c${c === 0 ? " z" : c === "h" ? " h" : ""}">${c}</span></div>`;
  const block = (g, rows, cont = false) => head(g, cont) + rows.map(row).join("");
  const P = byG.P;
  const at = (id) => P.findIndex(([x]) => x === id);
  const cols = [
    block("G", byG.G) + block("AU", byG.AU) + block("L", byG.L),
    block("NP", byG.NP) + block("P", P.slice(0, at("P28"))),
    block("P", P.slice(at("P28")), true) + block("R", byG.R) + block("S", byG.S),
    block("GR", byG.GR) + block("LB", byG.LB) + block("Q", byG.Q) + block("AD", byG.AD) + block("ST", byG.ST),
  ];
  const n = (k) => MAP.filter((r) => r[3] === k).length;
  const legend = `<div class="mp-legend">
    <span><b>${MAP.length} inventory items</b>, every one mapped</span>
    <span><b style="color:var(--proposal)">0</b> visible on arrival: ${n(0)}</span>
    <span><b>1</b> click: ${n(1)}</span><span><b>2</b> clicks: ${n(2)}</span><span><b>3</b> clicks: ${n(3)}</span>
    <span><b>h</b> hover, with click or key equivalent: ${n("h")}</span>
    <span style="margin-left:auto">› = then click · natural start shown per group</span>
  </div>`;
  const body = `${legend}<div class="mp-cols">${cols.map((c) => `<div class="mp-col">${c}</div>`).join("")}</div>`;
  return slide({
    num: 11, title: "Information map — every item, where it went, how many clicks",
    sub: "Essentials at 0, nearly everything else at 1–2, admin at 2, review editing and history at 3.",
    body,
    foot: "Clicks counted from the group’s natural start (header of each group). Library and paper rows assume the row or page is already open.",
  });
}
