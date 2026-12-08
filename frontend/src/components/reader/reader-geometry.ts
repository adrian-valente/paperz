/**
 * Geometry of the reader (sprint 5, slide 08): the thin toolbar floats over the top of the
 * document, so the page stack starts below it; from 1100 px of viewer width the page shares the
 * row with the margin-notes column (A6), below that the page takes the full width (the list of
 * annotations is one click away instead, never beside the page).
 *
 * "Fit width" fits the widest page into what is left of the viewer's width once the side padding
 * and, in the wide layout, the margin column are taken out — up to a comfortable reading size
 * (`MAX_FIT_PAGE_WIDTH`): on a large window the page and its notes stay centred on the sunk
 * background instead of growing past a readable line. Pure, unit-tested.
 */

import { fitScale, type PageSize } from "@/components/reader/zoom";

/** Height of the reader's toolbar, in px. */
export const TOOLBAR_HEIGHT = 44;
/** Offset of the first page from the top of the scroll content: the toolbar plus 24 px. A page
 * scrolled to (`scrollTop = entry.top`) sits right under the toolbar. */
export const STACK_TOP = TOOLBAR_HEIGHT + 24;
/** Space below the last page, in px. */
export const STACK_BOTTOM = 32;
/** Viewer width from which the notes sit in the margin (A6). */
export const MARGIN_MIN_WIDTH = 1100;
/** Gap between the page column and the note cards; the colour ticks and leaders live in it. */
export const MARGIN_GAP = 32;
/** Width of a margin note card (the deck's `rr-mnote`). */
export const NOTE_CARD_WIDTH = 236;
/** The widest a page gets at "fit width" (zoom 100 %). */
export const MAX_FIT_PAGE_WIDTH = 920;
/** Side padding of the page stack, wide and narrow. */
export const WIDE_SIDE_PADDING = 32;
export const NARROW_SIDE_PADDING = 16;

export interface ReaderGeometry {
  /** The margin-notes layout: the viewer is wide enough and the reader has a margin to show. */
  wide: boolean;
  /** Padding left and right of the page stack. */
  sidePadding: number;
  /** Width reserved right of the page column for the margin (gap + card), 0 when narrow. */
  marginWidth: number;
  /** The scale at which the widest page fills the page column, up to `MAX_FIT_PAGE_WIDTH` ("fit
   * width", zoom 100 %). */
  fit: number;
}

/**
 * The reader's layout for a viewer `containerWidth` px wide showing pages of `sizes` (at scale 1).
 * `withMargin`: the reader has margin notes to place (the annotation layer is on).
 */
export function readerGeometry(
  containerWidth: number,
  sizes: readonly PageSize[],
  { withMargin = true }: { withMargin?: boolean } = {},
): ReaderGeometry {
  const wide = withMargin && containerWidth >= MARGIN_MIN_WIDTH;
  const sidePadding = wide ? WIDE_SIDE_PADDING : NARROW_SIDE_PADDING;
  const marginWidth = wide ? MARGIN_GAP + NOTE_CARD_WIDTH : 0;
  const available = Math.max(0, containerWidth - 2 * sidePadding - marginWidth);
  return { wide, sidePadding, marginWidth, fit: fitScale(Math.min(available, MAX_FIT_PAGE_WIDTH), [...sizes]) };
}
