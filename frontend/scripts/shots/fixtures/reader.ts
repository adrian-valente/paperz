/**
 * The reader's PDFs (`GET /files/{artifact_id}`), generated here so pdf.js renders real pages and
 * text layers without a binary fixture:
 *
 * - Freehand: a 30-page, two-column paper in Times (title, authors, abstract, sections built from
 *   the real sample's abstract, summary fields, contributions and citation contexts; running
 *   heads, page numbers, an outline). Its 20 annotations (`READER_ANNOTATIONS`) are placed on
 *   real phrases of that layout, so their rects sit on the text, as the app would store them.
 * - BERT: the same, 8 pages, no annotation (the empty margin).
 * - A scan (pages of grey bars, no text layer) and a broken file, for the reader's edge states.
 *
 * Text widths come from the Times-Roman / Times-Bold AFM metrics, so centring and highlight rects
 * match what pdf.js draws.
 */

import type { components } from "../../../src/api/schema.d.ts";
import type { Action } from "../lib/actions.ts";
import { daysAgo, get, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { ADMIN, MEMBER } from "./auth.ts";
import { BERT, FREEHAND, type SamplePaper } from "./sample-data.ts";
import { BERT_PDF_ID, FREEHAND_ID, FREEHAND_PDF_ID } from "./papers.ts";

type AnnotationOut = components["schemas"]["AnnotationOut"];
type AnnotationColor = components["schemas"]["AnnotationColor"];

const PAGE_W = 612;
const PAGE_H = 792;

/** Times-Roman advance widths (1/1000 em) for ASCII 32..126 (StandardEncoding). */
const TIMES_ROMAN = [
  250, 333, 408, 500, 500, 833, 778, 333, 333, 333, 500, 564, 250, 333, 250, 278, 500, 500, 500, 500, 500, 500, 500, 500,
  500, 500, 278, 278, 564, 564, 564, 444, 921, 722, 667, 667, 722, 611, 556, 722, 722, 333, 389, 722, 611, 889, 722, 722,
  556, 722, 667, 556, 611, 722, 722, 944, 722, 722, 611, 333, 278, 333, 469, 500, 333, 444, 500, 444, 500, 444, 333, 500,
  500, 278, 278, 500, 278, 778, 500, 500, 500, 500, 333, 389, 278, 500, 500, 722, 500, 500, 444, 480, 200, 480, 541,
];
/** Times-Bold advance widths for ASCII 32..126. */
const TIMES_BOLD = [
  250, 333, 555, 500, 500, 1000, 833, 333, 333, 333, 500, 570, 250, 333, 250, 278, 500, 500, 500, 500, 500, 500, 500, 500,
  500, 500, 333, 333, 570, 570, 570, 500, 930, 722, 667, 722, 722, 667, 611, 778, 778, 389, 500, 778, 667, 944, 722, 778,
  611, 778, 722, 556, 667, 722, 722, 1000, 722, 722, 667, 333, 278, 333, 581, 500, 333, 500, 556, 444, 556, 444, 333, 500,
  556, 278, 333, 556, 278, 833, 556, 500, 556, 556, 444, 389, 333, 556, 500, 722, 500, 500, 444, 394, 220, 394, 520,
];

type Font = "F1" | "F2" | "F3";

function widthOf(text: string, size: number, font: Font = "F1"): number {
  const table = font === "F2" ? TIMES_BOLD : TIMES_ROMAN;
  let total = 0;
  for (const char of text) total += table[(char.codePointAt(0) ?? 32) - 32] ?? 500;
  return (total * size) / 1000;
}

/** The sample text in the PDF's 7-bit encoding. */
function asciify(text: string): string {
  return text
    .replace(/[\u2014]/g, "--")
    .replace(/[\u2013\u2212]/g, "-")
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/[\u201c\u201d]/g, '"')
    .replace(/\u2026/g, "...")
    .replace(/\u00d7/g, "x")
    .replace(/[^\x20-\x7e]/g, "");
}

function pdfString(text: string): string {
  return text.replace(/([()\\])/g, "\\$1");
}

/** Greedy wrap to `maxWidth` points. */
function wrap(text: string, maxWidth: number, size: number, font: Font = "F1", indent = 0): string[] {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(/\s+/).filter((part) => part !== "")) {
    const candidate = line === "" ? word : `${line} ${word}`;
    const room = maxWidth - (lines.length === 0 ? indent : 0);
    if (line !== "" && widthOf(candidate, size, font) > room) {
      lines.push(line);
      line = word;
    } else {
      line = candidate;
    }
  }
  if (line !== "") lines.push(line);
  return lines;
}

interface Line {
  x: number;
  /** Baseline, PDF units from the bottom. */
  y: number;
  size: number;
  font: Font;
  text: string;
  /** Column (0, 1), or -1 for page furniture and the title block. */
  column: number;
}

interface OutlineEntry {
  title: string;
  page: number;
  y: number;
}

const BODY = 9.6;
const LEADING = 11.8;
const COLUMN_X = [54, 318];
const COLUMN_W = 240;
const TOP = 736;
const BOTTOM = 62;

/** Lays out a paper in two columns over as many pages as it takes. */
class PaperLayout {
  pages: Line[][] = [[]];
  outline: OutlineEntry[] = [];
  private column = 0;
  private y = TOP;
  /** Where the columns start on page 1, under the title block. */
  private firstPageTop = TOP;

  private readonly runningHead: string;

  constructor(runningHead: string) {
    this.runningHead = runningHead;
  }

  private get page(): Line[] {
    return this.pages[this.pages.length - 1]!;
  }

  titleBlock(title: string, authors: string[]): void {
    let y = 712;
    for (const text of wrap(title, 430, 17, "F2")) {
      this.page.push({ x: (PAGE_W - widthOf(text, 17, "F2")) / 2, y, size: 17, font: "F2", text, column: -1 });
      y -= 21;
    }
    y -= 6;
    for (const text of wrap(authors.join("   "), 470, 10.5)) {
      this.page.push({ x: (PAGE_W - widthOf(text, 10.5)) / 2, y, size: 10.5, font: "F1", text, column: -1 });
      y -= 13;
    }
    this.y = y - 22;
  }

  private advance(height: number): void {
    if (this.y - height >= BOTTOM) return;
    if (this.column === 0) {
      this.column = 1;
      this.y = this.pages.length === 1 ? this.firstPageTop : TOP;
    } else {
      this.pages.push([]);
      this.column = 0;
      this.y = TOP;
    }
  }

  startColumns(): void {
    this.firstPageTop = this.y;
  }

  heading(text: string, size = 11): void {
    this.advance(LEADING * 4);
    this.y -= 6;
    if (size >= 11) this.outline.push({ title: text, page: this.pages.length, y: this.y + 12 });
    this.page.push({ x: COLUMN_X[this.column]!, y: this.y, size, font: "F2", text, column: this.column });
    this.y -= LEADING + 3;
  }

  paragraph(text: string, { indent = 10, centered = false }: { indent?: number; centered?: boolean } = {}): void {
    const lines = wrap(asciify(text), COLUMN_W, BODY, "F1", indent);
    lines.forEach((content, index) => {
      this.advance(LEADING);
      const width = widthOf(content, BODY);
      const x = centered ? COLUMN_X[this.column]! + (COLUMN_W - width) / 2 : COLUMN_X[this.column]! + (index === 0 ? indent : 0);
      this.page.push({ x, y: this.y, size: BODY, font: "F1", text: content, column: this.column });
      this.y -= LEADING;
    });
    this.y -= 3;
  }

  /** Running head and page number on every page but the first. */
  finish(): void {
    this.pages.forEach((lines, index) => {
      const number = String(index + 1);
      lines.push({ x: (PAGE_W - widthOf(number, 9)) / 2, y: 36, size: 9, font: "F1", text: number, column: -1 });
      if (index > 0) {
        lines.push({ x: (PAGE_W - widthOf(this.runningHead, 8, "F3")) / 2, y: 760, size: 8, font: "F3", text: this.runningHead, column: -1 });
      }
    });
  }
}

const SECTIONS = ["Introduction", "Related work", "Freehand", "Experimental setup", "Results", "Analysis", "Ablations", "Limitations", "Conclusion"];

function buildPaper(paper: SamplePaper, targetPages: number): PaperLayout {
  const layout = new PaperLayout(asciify(paper.title));
  layout.titleBlock(asciify(paper.title), paper.authors.map(asciify));
  layout.startColumns();
  layout.heading("Abstract", 10.5);
  layout.paragraph(paper.abstract, { indent: 0 });
  const field = (key: string): string => paper.fields.find(([name]) => name === key)?.[1] ?? paper.abstract;
  const paragraphs = [
    field("problem"),
    field("prior_limitations"),
    ...paper.contributions,
    ...paper.referenceSample.map((reference) => reference.context.replace(/…$/, ".")),
    field("key_idea"),
    field("approach"),
    field("evaluation"),
    field("results"),
    field("limitations"),
  ];
  let section = 0;
  let cursor = 0;
  while (layout.pages.length <= targetPages) {
    const title = SECTIONS[section % SECTIONS.length]!;
    layout.heading(`${section + 1}  ${title}`);
    for (let n = 0; n < 7; n += 1) {
      if (n === 3) layout.heading(`${section + 1}.${1 + Math.floor(n / 3)}  ${asciify(paper.referenceSample[(section + n) % paper.referenceSample.length]!.title).slice(0, 40)}`, 10);
      layout.paragraph(paragraphs[cursor % paragraphs.length]!);
      cursor += 1;
    }
    section += 1;
  }
  layout.pages = layout.pages.slice(0, targetPages);
  layout.outline = layout.outline.filter((entry) => entry.page <= targetPages);
  layout.finish();
  return layout;
}

/** A valid PDF (correct xref offsets) of the laid-out pages, with an outline. */
function buildPdf(pages: Line[][], outline: OutlineEntry[], extra: (page: number) => string = () => ""): string {
  const objects: string[] = [];
  const pageIds = pages.map((_, index) => 7 + index * 2);
  const outlineIds = outline.map((_, index) => 7 + pages.length * 2 + index);
  objects[1] = `<< /Type /Catalog /Pages 2 0 R${outline.length > 0 ? " /Outlines 6 0 R" : ""} >>`;
  objects[2] = `<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(" ")}] /Count ${pages.length} >>`;
  objects[3] = "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>";
  objects[4] = "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Bold >>";
  objects[5] = "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Italic >>";
  objects[6] =
    outline.length > 0
      ? `<< /Type /Outlines /First ${outlineIds[0]} 0 R /Last ${outlineIds.at(-1)} 0 R /Count ${outline.length} >>`
      : "<< /Type /Outlines /Count 0 >>";
  pages.forEach((lines, index) => {
    const pageId = pageIds[index]!;
    const ops = lines.map((line) => `BT /${line.font} ${line.size} Tf ${line.x.toFixed(2)} ${line.y.toFixed(2)} Td (${pdfString(line.text)}) Tj ET`);
    const stream = `${extra(index + 1)}${ops.join("\n")}`;
    objects[pageId] =
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${PAGE_W} ${PAGE_H}] /Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> /Contents ${pageId + 1} 0 R >>`;
    objects[pageId + 1] = `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`;
  });
  outline.forEach((entry, index) => {
    const links = [
      index > 0 ? `/Prev ${outlineIds[index - 1]} 0 R` : "",
      index < outline.length - 1 ? `/Next ${outlineIds[index + 1]} 0 R` : "",
    ].join(" ");
    objects[outlineIds[index]!] =
      `<< /Title (${pdfString(entry.title.replace(/\s+/g, " "))}) /Parent 6 0 R ${links} /Dest [${pageIds[entry.page - 1]} 0 R /XYZ 0 ${Math.round(entry.y)} null] >>`;
  });
  let pdf = "%PDF-1.4\n";
  const offsets: number[] = [];
  for (let id = 1; id < objects.length; id += 1) {
    offsets[id] = pdf.length;
    pdf += `${id} 0 obj\n${objects[id]}\nendobj\n`;
  }
  const xref = pdf.length;
  pdf += `xref\n0 ${objects.length}\n0000000000 65535 f \n`;
  for (let id = 1; id < objects.length; id += 1) pdf += `${String(offsets[id]).padStart(10, "0")} 00000 n \n`;
  pdf += `trailer\n<< /Size ${objects.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return pdf;
}

const FREEHAND_LAYOUT = buildPaper(FREEHAND, 30);
const BERT_LAYOUT = buildPaper(BERT, 8);

/** Grey text-line bars and no text at all: a scanned paper. */
function scanPdf(): string {
  const bars = (page: number): string => {
    let ops = "0.82 g\n";
    for (const column of [0, 1]) {
      for (let row = 0; row < 52; row += 1) {
        const width = (row + page) % 9 === 8 ? 150 : 236;
        ops += `${COLUMN_X[column]} ${TOP - row * 12.6} ${width} 6 re f\n`;
      }
    }
    return `${ops}0 g\n`;
  };
  return buildPdf([[], [], []], [], bars);
}

/** The normalized rects of `phrase` on page `page` (its `occurrence`-th match), over one or more
 * lines of one column. */
function rectsOf(layout: PaperLayout, page: number, phrase: string, occurrence = 0): AnnotationOut["rects"] {
  const lines = layout.pages[page - 1] ?? [];
  for (const column of [-1, 0, 1]) {
    const columnLines = lines.filter((line) => line.column === column && line.font !== "F3");
    let joined = "";
    const starts: number[] = [];
    for (const line of columnLines) {
      starts.push(joined.length === 0 ? 0 : joined.length + 1);
      joined = joined.length === 0 ? line.text : `${joined} ${line.text}`;
    }
    let at = -1;
    for (let n = 0; n <= occurrence; n += 1) at = joined.indexOf(phrase, at + 1);
    if (at === -1) continue;
    const end = at + phrase.length;
    const rects: AnnotationOut["rects"] = [];
    columnLines.forEach((line, index) => {
      const lineStart = starts[index]!;
      const lineEnd = lineStart + line.text.length;
      const from = Math.max(at, lineStart);
      const to = Math.min(end, lineEnd);
      if (from >= to) return;
      const x0 = line.x + widthOf(line.text.slice(0, from - lineStart), line.size, line.font);
      const x1 = line.x + widthOf(line.text.slice(0, to - lineStart), line.size, line.font);
      rects.push({
        x0: x0 / PAGE_W,
        y0: 1 - (line.y + line.size * 0.86) / PAGE_H,
        x1: x1 / PAGE_W,
        y1: 1 - (line.y - line.size * 0.24) / PAGE_H,
      });
    });
    return rects;
  }
  throw new Error(`reader fixture: "${phrase}" is not on page ${page}`);
}

/** `words` words of body text from line `lineIndex` of `column` on page `page` (to pick
 * annotation phrases). */
function phraseAt(layout: PaperLayout, page: number, column: number, lineIndex: number, words: number): string {
  const lines = (layout.pages[page - 1] ?? []).filter((line) => line.column === column && line.font === "F1");
  const text = lines.slice(lineIndex, lineIndex + 3).map((line) => line.text).join(" ");
  return text.split(" ").slice(1, 1 + words).join(" ");
}

interface AnnotationSpec {
  page: number;
  /** A phrase on the page, or a place to take one from. */
  phrase: string | { column: number; line: number; words: number };
  color: AnnotationColor;
  note: string | null;
  days: number;
  byMember?: boolean;
}

const SPECS: AnnotationSpec[] = [
  { page: 1, phrase: "is eventually outgrown by general methods", color: "blue", note: null, days: 3 },
  {
    page: 1,
    phrase: "give the model a shell, its own memory, and a meter",
    color: "yellow",
    note: "Core rule of the harness, stated up front. *Only* these three are fixed -- the model decides the rest at run time.",
    days: 2,
  },
  {
    page: 1,
    phrase: "and let it decide everything else",
    color: "green",
    note: "Key design choice of the paper. See section 3 for what counts as a 'decision'.",
    days: 2,
  },
  {
    page: 1,
    phrase: { column: 1, line: 18, words: 9 },
    color: "pink",
    note: "Results cover 11 settings; the per-benchmark split is in the main table.",
    days: 1.5,
  },
  { page: 2, phrase: { column: 0, line: 6, words: 7 }, color: "yellow", note: null, days: 1.4 },
  {
    page: 2,
    phrase: { column: 1, line: 24, words: 10 },
    color: "blue",
    note: "Summary of the main argument; the second figure illustrates it.",
    days: 1.3,
    byMember: true,
  },
  { page: 3, phrase: { column: 0, line: 12, words: 8 }, color: "green", note: "See the related work.", days: 1.2 },
  { page: 3, phrase: { column: 1, line: 30, words: 6 }, color: "yellow", note: null, days: 1.1 },
  { page: 4, phrase: { column: 0, line: 20, words: 9 }, color: "purple", note: "Question: which resources does the meter report?", days: 1 },
  { page: 5, phrase: { column: 1, line: 8, words: 7 }, color: "yellow", note: null, days: 0.9 },
  { page: 6, phrase: { column: 0, line: 33, words: 10 }, color: "green", note: "Ablation removes one component per run; clear setup.", days: 0.8 },
  { page: 8, phrase: { column: 1, line: 14, words: 8 }, color: "pink", note: null, days: 0.7 },
  { page: 10, phrase: { column: 0, line: 4, words: 9 }, color: "blue", note: "Table with the main numbers, for later reference.", days: 0.6 },
  { page: 12, phrase: { column: 1, line: 40, words: 7 }, color: "yellow", note: null, days: 0.5 },
  { page: 14, phrase: { column: 0, line: 26, words: 8 }, color: "green", note: "Limitations section: small benchmarks, wide intervals.", days: 0.4 },
  { page: 17, phrase: { column: 1, line: 10, words: 9 }, color: "yellow", note: null, days: 0.3 },
  { page: 20, phrase: { column: 0, line: 15, words: 7 }, color: "blue", note: "Is a per-domain cost table included?", days: 0.25 },
  { page: 23, phrase: { column: 1, line: 36, words: 8 }, color: "pink", note: null, days: 0.2 },
  { page: 26, phrase: { column: 0, line: 6, words: 8 }, color: "green", note: "Conclusion restates the main findings briefly.", days: 0.1 },
  { page: 29, phrase: { column: 1, line: 21, words: 7 }, color: "yellow", note: null, days: 0.05 },
];

/** Freehand's 20 annotations on the generated PDF. */
const READER_ANNOTATIONS: AnnotationOut[] = SPECS.map((spec, index) => {
  const phrase =
    typeof spec.phrase === "string" ? spec.phrase : phraseAt(FREEHAND_LAYOUT, spec.page, spec.phrase.column, spec.phrase.line, spec.phrase.words);
  const author = spec.byMember === true ? MEMBER : ADMIN;
  return {
    id: uuid(0xf1, index + 1),
    paper_id: FREEHAND_ID,
    artifact_id: FREEHAND_PDF_ID,
    author: { id: author.id, name: author.name },
    can_delete: spec.byMember !== true,
    can_edit: spec.byMember !== true,
    color: spec.color,
    page: spec.page,
    quote: phrase,
    note_md: spec.note,
    rects: rectsOf(FREEHAND_LAYOUT, spec.page, phrase),
    created_at: daysAgo(spec.days),
    updated_at: daysAgo(spec.days),
  };
});

/** The annotation selected in the "selected" shots (a note on page 1, beside another one). */
export const SELECTED_ANNOTATION_ID = READER_ANNOTATIONS[2]!.id;

/** The reader shots answer Freehand's annotations from the generated PDF's layout. */
export const readerAnnotations: FixtureRoute[] = [
  get("/api/v1/papers/{paper_id}/annotations", ({ params }) =>
    params.paper_id !== FREEHAND_ID
      ? undefined
      : { current_artifact_id: FREEHAND_PDF_ID, current: READER_ANNOTATIONS, other_pdfs: [] },
  ),
];

const PDFS = new Map<string, string>([
  [BERT_PDF_ID, buildPdf(BERT_LAYOUT.pages, BERT_LAYOUT.outline)],
  [FREEHAND_PDF_ID, buildPdf(FREEHAND_LAYOUT.pages, FREEHAND_LAYOUT.outline)],
]);

/** Freehand's file is a scan: pages without a text layer. */
export const scannedFreehand: FixtureRoute[] = [
  get("/api/v1/files/{artifact_id}", ({ params }) =>
    params.artifact_id === FREEHAND_PDF_ID ? reply.raw(scanPdf(), "application/pdf") : undefined,
  ),
];

/** Freehand's file is not a PDF: the viewer's load error. */
export const brokenFreehand: FixtureRoute[] = [
  get("/api/v1/files/{artifact_id}", ({ params }) =>
    params.artifact_id === FREEHAND_PDF_ID ? reply.raw("This is not a PDF.", "application/pdf") : undefined,
  ),
];

export const routes: FixtureRoute[] = [
  get("/api/v1/files/{artifact_id}", ({ params }) => {
    const pdf = PDFS.get(params.artifact_id);
    return pdf === undefined ? reply.status(404) : reply.raw(pdf, "application/pdf");
  }),
];

// ---- Steps of the reader shots (routes.ts) ----

/** The reader is ready when a page is painted; its text layer comes a moment later. */
export const READER_READY = "css=.react-pdf__Page canvas";
export const READER_TEXT = "css=.textLayer span";

/** Scrolls the reader's document with the mouse wheel (a user scroll, which hides the toolbar). */
export const readerWheel =
  (deltaY: number): Action =>
  async (page) => {
    const box = await page.locator('css=[data-testid="reader-scroll"]').boundingBox();
    if (box === null) return;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.wheel(0, deltaY);
  };

/** Selects the text-layer span holding `fragment` on `pageNumber` and releases the mouse there. */
export const selectReaderText =
  (pageNumber: number, fragment: string): Action =>
  async (page) => {
    await page.evaluate(
      ({ pageNumber, fragment }) => {
        const layer = document.querySelector(`[data-reader-page="${pageNumber}"] .textLayer`);
        const span = Array.from(layer?.querySelectorAll("span") ?? []).find((candidate) =>
          (candidate.textContent ?? "").includes(fragment),
        );
        const text = span?.firstChild;
        if (text == null) throw new Error(`no text span holds "${fragment}"`);
        const start = (text.textContent ?? "").indexOf(fragment);
        const range = document.createRange();
        range.setStart(text, start);
        range.setEnd(text, (text.textContent ?? "").length);
        window.getSelection()?.removeAllRanges();
        window.getSelection()?.addRange(range);
        document.querySelector('[data-testid="reader-scroll"]')?.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
      },
      { pageNumber, fragment },
    );
  };

/** Scrolls the whole 30-page PDF with the wheel (150 × 260 px, a wheel event per frame) and
 * prints the frame times and long tasks seen meanwhile (`reader-perf`, opt-in). */
export const measureReaderScroll: Action = async (page) => {
  await page.evaluate(() => {
    const perf = { longTasks: [] as number[], frames: [] as number[], running: true };
    (window as unknown as { __readerPerf: typeof perf }).__readerPerf = perf;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) perf.longTasks.push(entry.duration);
    }).observe({ type: "longtask" });
    let last = performance.now();
    const tick = (now: number): void => {
      perf.frames.push(now - last);
      last = now;
      if (perf.running) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  const box = await page.locator('css=[data-testid="reader-scroll"]').boundingBox();
  if (box === null) return;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  const started = Date.now();
  for (let step = 0; step < 150; step += 1) {
    await page.mouse.wheel(0, 260);
    await page.waitForTimeout(16);
  }
  const elapsed = Date.now() - started;
  const result = await page.evaluate(() => {
    const perf = (window as unknown as { __readerPerf: { longTasks: number[]; frames: number[]; running: boolean } }).__readerPerf;
    perf.running = false;
    const frames = perf.frames.slice(1).sort((a, b) => a - b);
    const at = (q: number): number => Math.round(frames[Math.min(frames.length - 1, Math.floor(frames.length * q))] ?? 0);
    return {
      frames: frames.length,
      p50: at(0.5),
      p95: at(0.95),
      max: Math.round(frames.at(-1) ?? 0),
      over50ms: frames.filter((frame) => frame > 50).length,
      longTasks: perf.longTasks.length,
      longTaskMs: Math.round(perf.longTasks.reduce((sum, value) => sum + value, 0)),
      longestTaskMs: Math.round(Math.max(0, ...perf.longTasks)),
      page: (document.querySelector('[data-testid="page-jump-input"]') as HTMLInputElement | null)?.value,
      cards: document.querySelectorAll('[data-testid^="margin-note-"]').length,
      canvases: document.querySelectorAll(".react-pdf__Page canvas").length,
    };
  });
  console.log(`reader scroll (${elapsed} ms): ${JSON.stringify(result)}`);
};

/** Reloads the reader with its PDF request held open (the loading state). */
export const holdReaderFile: Action = async (page) => {
  await page.route("**/api/v1/files/**", () => {
    // Never answered: the viewer keeps waiting for the PDF.
  });
  await page.reload({ waitUntil: "domcontentloaded" });
};
