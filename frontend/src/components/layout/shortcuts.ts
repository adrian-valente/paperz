/**
 * Every keyboard shortcut of the app, for the keyboard help (`?`). Keep in sync with the code
 * that handles them: the shell (`use-shell-shortcuts.ts`: `/`, `?`, ⌘\), the windowed lists
 * (`primitives/use-windowed-list.ts`; Enter / R / G in `routes/library/reading-list.tsx`), the
 * disclosure rows and sheets (Esc), the paper page (J/K, `components/papers/paper-list-context.ts`),
 * the graph's canvas walk and sheet (`routes/graph/graph-canvas.tsx`, `graph-side-panel.tsx`), the
 * note editor (⌘Enter) and the reader (`components/reader/PdfViewer.tsx`: + / −, / and ⌘F;
 * `pdf-search-panel.tsx`: Enter; `components/annotations/annotation-card.tsx` and
 * `annotation-popover.tsx`: ⌘Enter; `reader-annotations.tsx`: Esc).
 */

/** One key or chord; `mod` renders as ⌘ on Apple platforms and Ctrl elsewhere. */
export type ShortcutKey = string;

interface Shortcut {
  /** Alternatives, each a chord of keys pressed together. */
  keys: ShortcutKey[][];
  label: string;
}

export interface ShortcutGroup {
  title: string;
  shortcuts: Shortcut[];
}

export const SHORTCUT_GROUPS: readonly ShortcutGroup[] = [
  {
    title: "Anywhere",
    shortcuts: [
      { keys: [["/"]], label: "Search" },
      { keys: [["?"]], label: "Show these shortcuts" },
      { keys: [["mod", "\\"]], label: "Show or hide the sidebar" },
      { keys: [["Esc"]], label: "Close an open row, sheet, menu or dialog" },
    ],
  },
  {
    title: "Lists",
    shortcuts: [
      { keys: [["↑"], ["↓"]], label: "Previous or next row" },
      { keys: [["Home"], ["End"]], label: "First or last row" },
      { keys: [["Page Up"], ["Page Down"]], label: "One screen up or down" },
      { keys: [["Enter"]], label: "Open the paper" },
      { keys: [["R"]], label: "Read the paper (library)" },
      { keys: [["G"]], label: "Open the paper's graph (library)" },
    ],
  },
  {
    title: "Paper",
    shortcuts: [
      { keys: [["J"], ["K"]], label: "Next or previous paper in the list you came from" },
      { keys: [["mod", "Enter"]], label: "Save your note" },
    ],
  },
  {
    title: "Graph",
    shortcuts: [
      { keys: [["←"], ["→"]], label: "Walk the papers, most cited first" },
      { keys: [["Enter"]], label: "Show the paper, then open it" },
      { keys: [["C"]], label: "Center the graph on the shown paper" },
    ],
  },
  {
    title: "Reader",
    shortcuts: [
      { keys: [["+"], ["−"]], label: "Zoom in or out" },
      { keys: [["/"], ["mod", "F"]], label: "Search in the PDF" },
      { keys: [["Enter"], ["⇧", "Enter"]], label: "Next or previous match (search in the PDF)" },
      { keys: [["mod", "Enter"]], label: "Save the note of a highlight" },
      { keys: [["Esc"]], label: "Close the search, outline or menu; clear the selected highlight" },
    ],
  },
];

export function isApplePlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  return /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent);
}

/** The text of one key on this platform. */
export function keyLabel(key: ShortcutKey, apple = isApplePlatform()): string {
  if (key === "mod") return apple ? "⌘" : "Ctrl";
  return key;
}

/** `aria-keyshortcuts` of the controls that show or hide the sidebar (⌘\ or Ctrl+\). */
export const SIDEBAR_KEYSHORTCUTS = "Meta+\\ Control+\\";
