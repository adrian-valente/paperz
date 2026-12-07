import { slide, win, pin, rail, railbar, icon, CITE_KEY, typeTag } from "./kit.mjs";
import { bert, esc } from "./paper.mjs";

// Illustrative primary types and in-library citation counts for BERT's 18 sample references.
const REF_TYPE = ["observation", "method", "method", "method", "method", "method", "observation", "method", "experiment", "method", "method", "observation", "method", "method", "observation", "method", "observation", "method"];
const REF_CITES = [5, 2, 3, 2, 3, 1, 6, 9, 4, 3, 14, 18, 2, 1, 11, 4, 3, 31];
const SHORT = { 0: "CoLA", 6: "SWAG", 7: "ULMFiT", 10: "ELMo", 11: "GLUE", 16: "Quora Question Pairs", 17: "Attention is All you Need" };
const CITE_VAR = { uses_data: "--color-cite-uses-data", uses_method: "--color-cite-uses-method", builds_on: "--color-cite-builds-on", compares_against: "--color-cite-compares", supports: "--color-cite-supports", contradicts: "--color-cite-contradicts", background: "--color-cite-background" };
const TYPE_VAR = (k) => `--color-type-${k}`;

function rng(seed) { let s = seed; return () => ((s = (s * 1664525 + 1013904223) % 4294967296) / 4294967296); }

export function graphSvg({ W = 760, H = 876, cx = 330, cy = 500 } = {}) {
  const R = bert.references_sample;
  const rand = rng(7);
  const nodes = [];
  // references: inner ring, slight jitter (force-like)
  R.forEach((r, i) => {
    const a = (i / R.length) * Math.PI * 2 + 0.35 + (rand() - 0.5) * 0.18;
    const rad = 150 + rand() * 95 + (REF_CITES[i] > 10 ? -25 : 0);
    nodes.push({ x: cx + Math.cos(a) * rad, y: cy + Math.sin(a) * rad * 0.92, r: 5 + 2.1 * Math.sqrt(REF_CITES[i]), type: REF_TYPE[i], cite: CITE_KEY[r.citation_types[0]], i, ref: true, dashed: i === 16 });
  });
  // 49 cited-by: outer ring, small, unlabelled
  const TY = ["method", "method", "experiment", "observation", "method", "review", "theory", "method", "experiment", "opinion"];
  const CT = ["builds_on", "uses_method", "background", "background", "compares_against", "uses_method", "builds_on"];
  for (let k = 0; k < 49; k++) {
    const a = (k / 49) * Math.PI * 2 + rand() * 0.08;
    const rad = 285 + rand() * 60;
    nodes.push({ x: cx + Math.cos(a) * rad, y: cy + Math.sin(a) * rad * 0.9, r: 3.2 + rand() * 2.6, type: TY[k % TY.length], cite: CT[(k * 3) % CT.length], ref: false, dashed: k % 17 === 5 });
  }
  const edges = nodes.map((n) => `<line x1="${cx}" y1="${cy}" x2="${n.x.toFixed(1)}" y2="${n.y.toFixed(1)}" style="stroke:var(${CITE_VAR[n.cite]});stroke-width:${n.ref ? 1.6 : 1};opacity:${n.ref ? (n.i === 17 ? 1 : 0.8) : 0.32}"/>`).join("");
  const circles = nodes.map((n) => {
    const fill = `var(${TYPE_VAR(n.type)})`;
    if (n.dashed) return `<circle cx="${n.x.toFixed(1)}" cy="${n.y.toFixed(1)}" r="${n.r.toFixed(1)}" style="fill:color-mix(in srgb, ${fill} 30%, var(--color-bg));stroke:${fill};stroke-width:1.5;stroke-dasharray:2.5 2"/>`;
    return `<circle cx="${n.x.toFixed(1)}" cy="${n.y.toFixed(1)}" r="${n.r.toFixed(1)}" style="fill:${fill};stroke:var(--color-bg);stroke-width:2"/>`;
  }).join("");
  const sel = nodes[17];
  const labels = nodes.filter((n) => n.ref && SHORT[n.i] !== undefined).map((n) => {
    const right = n.x >= cx;
    const tx = right ? n.x + n.r + 7 : n.x - n.r - 7;
    const strong = n.i === 17;
    return `<text x="${tx.toFixed(1)}" y="${(n.y + 4).toFixed(1)}" text-anchor="${right ? "start" : "end"}" style="font:${strong ? 600 : 500} 12px var(--font-sans);fill:var(${strong ? "--color-ink" : "--color-ink-2"});paint-order:stroke;stroke:var(--color-bg);stroke-width:4px;stroke-linejoin:round">${esc(SHORT[n.i])}</text>`;
  }).join("");
  const center = `<circle cx="${cx}" cy="${cy}" r="34" style="fill:none;stroke:var(--color-accent-text);stroke-width:1.5;opacity:.35"/>
    <circle cx="${cx}" cy="${cy}" r="25" style="fill:none;stroke:var(--color-accent-text);stroke-width:2;opacity:.7"/>
    <circle cx="${cx}" cy="${cy}" r="19" style="fill:var(--color-type-method);stroke:var(--color-bg);stroke-width:3"/>
    <text x="${cx}" y="${cy + 54}" text-anchor="middle" style="font:600 15px var(--font-serif);fill:var(--color-ink);paint-order:stroke;stroke:var(--color-bg);stroke-width:5px">BERT</text>`;
  const selRing = `<circle cx="${sel.x.toFixed(1)}" cy="${sel.y.toFixed(1)}" r="${(sel.r + 5).toFixed(1)}" style="fill:none;stroke:var(--color-ink);stroke-width:2"/>`;
  return { svg: `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="position:absolute;left:0;top:0">${edges}${circles}${selRing}${labels}${center}</svg>`, sel };
}

export function s06() {
  const { svg, sel } = graphSvg();
  const capsule = `<div class="rr-capsule" style="left:20px;top:16px">
    <span class="cb on" style="padding-left:8px"><span style="width:10px;height:10px;border-radius:50%;background:var(--color-type-method);box-shadow:0 0 0 2px var(--color-accent-text)"></span>BERT<span style="color:var(--color-ink-2);display:inline-flex">${icon("x", "s12")}</span></span>
    <span class="div"></span>
    <span class="rr-seg"><span class="on">1 hop</span><span>2 hops</span><span>Library</span></span>
    <span class="div"></span>
    <span class="rr-seg"><span class="on">Force</span><span>By year</span></span>
    <span class="div"></span>
    <span class="cb">${icon("tag", "s14")}Highlight${icon("chevD", "s12")}</span>
    <span class="cb on">${icon("layers", "s14")}Legend${icon("chevD", "s12")}</span>
  </div>`;
  const counts = { uses_data: 4, uses_method: 1, builds_on: 2, compares_against: 6, supports: 0, contradicts: 0, background: 6 };
  const edgeRows = [["uses_data", "Uses data / resource"], ["uses_method", "Uses method / tool"], ["builds_on", "Builds on"], ["compares_against", "Compares against"], ["supports", "Supports"], ["contradicts", "Contradicts"], ["background", "Background"]]
    .map(([k, n]) => `<div class="rr-mi" style="height:30px"><span style="width:16px;height:3px;border-radius:2px;background:var(${CITE_VAR[k]})"></span><span${counts[k] ? "" : ' style="color:var(--color-ink-2)"'}>${n}</span><span class="r tnum" style="margin-left:auto">${counts[k]}</span><span class="rr-toggle${k === "supports" || k === "contradicts" ? "" : " on"}" style="margin-left:8px"></span></div>`).join("");
  const legend = `<div class="rr-pop" style="left:430px;top:68px;width:290px;padding:8px">
    <div class="rr-mh caps">Edges · citation type</div>${edgeRows}
    <div class="rr-msep"></div>
    <div class="rr-mh caps">Nodes</div>
    <div style="padding:4px 10px 8px;display:grid;grid-template-columns:1fr 1fr;gap:6px 10px;font-size:12px">
      ${["Method / tool / algorithm", "Observation / dataset", "Experiment", "Review / survey", "Theory / framework", "Opinion / perspective"].map((t) => typeTag(t)).join("")}
    </div>
    <div style="padding:2px 10px 6px;display:flex;gap:16px;font-size:12px;color:var(--color-ink-2);align-items:center">
      <span style="display:inline-flex;align-items:center;gap:6px"><svg width="22" height="12"><circle cx="4" cy="6" r="3" style="fill:var(--color-ink-3)"/><circle cx="15" cy="6" r="5.5" style="fill:var(--color-ink-3)"/></svg>size = cited in library</span>
      <span style="display:inline-flex;align-items:center;gap:6px"><svg width="14" height="14"><circle cx="7" cy="7" r="5.5" style="fill:none;stroke:var(--color-ink-2);stroke-width:1.5;stroke-dasharray:2.5 2"/></svg>needs PDF</span>
    </div>
  </div>`;
  const ctx = bert.references_sample[17].context.replace(/\s+/g, " ");
  const sheet = `<div class="rr-sheet" style="right:16px;top:16px;width:340px;display:flex;flex-direction:column;gap:0">
    <div style="display:flex;align-items:center;gap:8px">${typeTag("Method / tool / algorithm")}<span class="muted" style="font-size:12.5px">· 2017 · cited by 31 in library</span><span style="margin-left:auto;color:var(--color-ink-2);display:inline-flex">${icon("x", "s14")}</span></div>
    <h3 style="margin-top:10px">Attention is All you Need</h3>
    <div class="muted" style="font-size:13px;margin-top:4px">Ashish Vaswani, Noam Shazeer, Niki Parmar +5</div>
    <p class="serif" style="font-size:15.5px;line-height:24px;margin-top:14px">Introduces the Transformer, an encoder-decoder built only on attention, without recurrence or convolution; it sets a new BLEU state of the art on WMT 2014 translation while training far faster.</p>
    <div style="display:flex;gap:8px;margin-top:16px"><span class="rr-btn primary">${icon("ext", "s14")}Open paper</span><span class="rr-btn">${icon("target", "s14")}Center here</span></div>
    <div style="margin-top:22px;padding-top:16px;border-top:1px solid var(--color-line)">
      <div class="caps" style="margin-bottom:8px">How BERT cites it</div>
      <div style="display:flex;gap:6px;margin-bottom:10px"><span class="rr-cite c-builds_on">Builds on</span><span class="rr-cite c-uses_method">Uses method</span></div>
      <p class="serif" style="font-size:14px;line-height:21px;color:var(--color-ink-2)">${esc(ctx.replace(/^[“"]+|[”"]+$/g, "").slice(0, 186))}…</p>
      <div style="margin-top:8px;font-size:12.5px"><span class="rr-lnk">Read at p. 3</span></div>
    </div>
    <div style="margin-top:18px;padding-top:14px;border-top:1px solid var(--color-line);font-size:12px;color:var(--color-ink-2);display:flex;gap:6px;align-items:center">${icon("info", "s12")}Esc closes · ↵ opens · C centers here</div>
  </div>`;
  const zoom = `<div class="rr-zoom" style="left:20px;bottom:20px"><span>${icon("plus", "s14")}</span><span>${icon("dash", "s14")}</span><span>${icon("fit", "s14")}</span></div>
    <div style="position:absolute;left:72px;bottom:24px;font-size:12px;color:var(--color-ink-2)">68 nodes · 1 hop · 18 references, 49 cited by</div>`;
  const app = `${railbar("graph")}
  <div class="rr-main"><div class="rr-canvas"></div>${svg}${capsule}${legend}${sheet}${zoom}</div>`;
  const body = `
  ${win({ w: 1160, h: 876, theme: "dark", inner: app })}
  ${pin(1, 66, 4)}
  ${pin(2, 760, 82)}
  ${pin(3, 386, 470)}
  ${pin(4, 214, 312)}
  ${pin(5, 794, 4)}
  ${pin(6, 60, 838)}
  ${rail([
    [1, "A9 · Control capsule", "One floating capsule: the centred paper (× leaves ego mode), 1 hop / 2 hops / Library, Force / By year, Highlight label, Legend. The only blurred surface in the app: 44 px tall."],
    [2, "Legend = edge toggles", "Each citation type is a row with its colour, count and a switch: the legend and the filter are the same control. Node colour = paper type, size = cited in library, dashed = needs PDF."],
    [3, "Centre unmistakable", "BERT carries a double accent halo and the only serif label; references sit inside, its 49 citing papers form the faint outer ring."],
    [4, "Quiet labels", "Only the most-cited and the selected node are labelled; every node names itself on hover or keyboard focus (Tab walks nodes by citation count)."],
    [5, "Node sheet", "Title, year, type, in-library citations, authors, TL;DR, how the centre cites it (types + context). Open paper or Center here; the canvas never reflows behind it."],
    [6, "Lazy and capped", "Cytoscape loads only on this route. Above 400 nodes, labels and edge colours drop to a static layer while panning."],
  ], { gap: 14 })}
  `;
  return slide({
    num: 6, title: "Graph — dark",
    sub: "BERT’s ego graph: a full-bleed canvas, one capsule of controls, one sheet for the selected paper.",
    dark: true, body,
    foot: "Real references and citation types of BERT. Node types, sizes, cited-by edges and the TL;DR of Attention is All you Need are illustrative.",
  });
}
