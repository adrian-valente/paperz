/**
 * Splitting a live Markdown answer into blocks (S7, performance): the answer streams as text
 * deltas, and re-parsing the whole Markdown on every frame is quadratic over a long stream. The
 * answer is split at blank lines that are block boundaries in Markdown too, so every finished
 * block renders exactly as it would in the whole-content render, and only the growing tail is
 * re-parsed:
 *
 * - never inside a fenced code block (a closing fence must use the same character and be at
 *   least as long as the opening one);
 * - never inside an HTML comment;
 * - never when the next line is indented (list-item continuation, code inside the item,
 *   indented code) — the blank line stays inside the block;
 * - never inside a loose list or a table (a blank line there does not end the block);
 * - never after a link/footnote definition line (`[x]: …`, `[^x]: …`): definitions must stay
 *   visible to the whole document, so from the first definition on, the rest is one tail.
 */

interface Fence {
  char: "`" | "~";
  length: number;
}

/** The opening fence of a line, if it starts one (at most 3 spaces of indent, ≥3 chars). */
function openingFence(trimmed: string): Fence | null {
  const match = /^(`{3,}|~{3,})/.exec(trimmed);
  if (match === null) return null;
  const chars = match[1]!;
  return { char: chars[0] as "`" | "~", length: chars.length };
}

/** True when `trimmed` closes `fence` (same char, at least as long, nothing but whitespace after). */
function closesFence(trimmed: string, fence: Fence): boolean {
  const match = new RegExp(`^(${fence.char}{${fence.length},})\\s*$`).exec(trimmed);
  return match !== null;
}

const isListItem = (trimmed: string) => /^([-*+]|\d+[.)])\s/.test(trimmed);
const isTableRow = (trimmed: string) => trimmed.startsWith("|");
/** A link or footnote definition line (`[x]: …`, `[^x]: …`). */
const isDefinitionLine = (trimmed: string) => /^\[[^\]]+\]:\s*/.test(trimmed);

/**
 * Split `content` into blocks at blank-line boundaries. All blocks but the last are
 * "finished" (a later blank line follows them). Pure.
 */
export function splitMarkdownBlocks(content: string): string[] {
  const lines = content.split("\n");
  // Link/footnote definitions apply document-wide in CommonMark: once any appears, the
  // blocks must not be rendered separately (a use before the definition would stay literal),
  // so the whole answer is one block.
  if (lines.some((line) => isDefinitionLine(line.trim()))) return content === "" ? [] : [content];
  const blocks: string[] = [];
  let current: string[] = [];
  let pendingBlanks: string[] = [];
  let fence: Fence | null = null;
  let inHtmlComment = false;
  let definitionsStarted = false;

  const flush = () => {
    if (current.length > 0) {
      blocks.push(current.join("\n"));
      current = [];
    }
    pendingBlanks = [];
  };
  const blockIsListOrTable = () =>
    current.length > 0 && (isListItem((current[0] ?? "").trim()) || isTableRow((current[0] ?? "").trim()));

  for (const line of lines) {
    const trimmed = line.trim();
    if (inHtmlComment) {
      current.push(line);
      if (trimmed.includes("-->")) inHtmlComment = false;
      continue;
    }
    if (fence !== null) {
      current.push(line);
      if (closesFence(trimmed, fence)) fence = null;
      continue;
    }
    const open = openingFence(trimmed);
    if (open !== null) {
      // A fence indented as list content (inside a list item) does not start a new block:
      // keep the blank lines, like continuation lines, or it would render outside the list.
      const indented = line.startsWith(" ") || line.startsWith("\t");
      if (pendingBlanks.length > 0) {
        if (!definitionsStarted && !indented) flush(); // a blank line before a top-level fence is a boundary
        else current.push(...pendingBlanks);
        pendingBlanks = [];
      }
      fence = open;
      current.push(line);
      continue;
    }
    if (trimmed.startsWith("<!--")) {
      if (pendingBlanks.length > 0) flush();
      inHtmlComment = true;
      current.push(line);
      if (trimmed.includes("-->")) inHtmlComment = false;
      continue;
    }
    if (isDefinitionLine(trimmed)) definitionsStarted = true; // unreachable: handled above
    if (trimmed === "") {
      pendingBlanks.push(line);
      continue;
    }
    if (pendingBlanks.length > 0) {
      // Split at the blank line unless the block continues: a loose list/table (both sides
      // list/table), an indented next line (list continuation / indented code), or definitions.
      const continues =
        definitionsStarted ||
        line.startsWith(" ") ||
        line.startsWith("\t") ||
        (blockIsListOrTable() && (isListItem(trimmed) || isTableRow(trimmed)));
      if (continues) current.push(...pendingBlanks);
      else flush();
      pendingBlanks = [];
    }
    current.push(line);
  }
  flush();
  return blocks;
}
