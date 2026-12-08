/**
 * Hover between a highlight and its note (A6): hovering a margin card lights its passage on the
 * page, hovering the passage lights its card. Every element of an annotation (its highlight
 * rects, colour tick, card, list entry) carries `data-annotation-id`; the hovered one's get
 * `data-hovered`, and the page under a hovered highlight gets `data-hovering` (a pointer cursor
 * over its text). Set on the DOM directly: a hover re-renders nothing, so moving the pointer
 * over a page costs no React work.
 */

import { useCallback, useEffect, useRef } from "react";

function selector(id: string): string {
  return `[data-annotation-id="${id.replace(/["\\]/g, "\\$&")}"]`;
}

function mark(id: string, on: boolean): void {
  for (const element of document.querySelectorAll(selector(id))) {
    if (on) element.setAttribute("data-hovered", "");
    else element.removeAttribute("data-hovered");
  }
}

function markPage(page: number | null, on: boolean): void {
  if (page == null) return;
  const element = document.querySelector(`[data-reader-page="${page}"]`);
  if (on) element?.setAttribute("data-hovering", "");
  else element?.removeAttribute("data-hovering");
}

/** `setHovered(id, page?)`: the annotation under the pointer (`null`: none); `page` when the
 * pointer is over the highlight itself (the text there shows a pointer). */
export function useHoverSync(): (id: string | null, page?: number | null) => void {
  const current = useRef<{ id: string | null; page: number | null }>({ id: null, page: null });
  const setHovered = useCallback((id: string | null, page: number | null = null) => {
    const previous = current.current;
    if (previous.id === id && previous.page === page) return;
    if (previous.id != null && previous.id !== id) mark(previous.id, false);
    if (previous.page !== page) markPage(previous.page, false);
    if (id != null) mark(id, true);
    markPage(id != null ? page : null, true);
    current.current = { id, page: id != null ? page : null };
  }, []);
  useEffect(
    () => () => {
      const { id, page } = current.current;
      if (id != null) mark(id, false);
      markPage(page, false);
    },
    [],
  );
  return setHovered;
}
