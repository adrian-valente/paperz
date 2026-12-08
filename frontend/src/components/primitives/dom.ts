/**
 * Small DOM helpers shared by the primitives (FLIP, windowing, disclosure rows).
 */

const SCROLLABLE = new Set(["auto", "scroll", "overlay"]);

/**
 * The nearest ancestor of `element` that scrolls vertically, or `null` when the page itself (the
 * window) scrolls.
 */
export function scrollContainerOf(element: Element): HTMLElement | null {
  const view = element.ownerDocument.defaultView;
  let node = element.parentElement;
  while (node !== null && node !== element.ownerDocument.body) {
    const overflowY = view?.getComputedStyle(node).overflowY ?? "";
    if (SCROLLABLE.has(overflowY)) return node;
    node = node.parentElement;
  }
  return null;
}

/** The viewport of a scroll container (`null` = the window) in client coordinates. */
export function viewportRect(container: HTMLElement | null): { top: number; height: number } {
  if (container === null) return { top: 0, height: window.innerHeight };
  const rect = container.getBoundingClientRect();
  return { top: rect.top + container.clientTop, height: container.clientHeight };
}

/** The space covered at the top of a scroll container (`null` = the window) by bars that stay
 * there: its `scroll-padding-top` (the shell sets the window's under the narrow window's sticky
 * top bar), in px. */
export function scrollPaddingTopOf(container: HTMLElement | null): number {
  const element = container ?? document.documentElement;
  const value = Number.parseFloat(element.ownerDocument.defaultView?.getComputedStyle(element).scrollPaddingTop ?? "");
  return Number.isFinite(value) ? value : 0;
}

/** Scrolls a container (`null` = the window) by `delta` px, instantly. */
export function scrollByInstant(container: HTMLElement | null, delta: number): void {
  if (delta === 0) return;
  if (container === null) window.scrollTo({ top: window.scrollY + delta, behavior: "instant" });
  else container.scrollTop += delta;
}

/**
 * Everything laid out after `element` that moves when its height changes: its following
 * siblings, then its parent's following siblings, and so on up to (excluding) `scope`. Stops
 * below <body> so portals (menus, dialogs) are never included.
 */
export function followingElements(element: Element, scope: Element | null): HTMLElement[] {
  const result: HTMLElement[] = [];
  let node: Element = element;
  while (node !== scope) {
    const parent = node.parentElement;
    if (parent === null || parent === node.ownerDocument.body) break;
    for (let sibling = node.nextElementSibling; sibling !== null; sibling = sibling.nextElementSibling) {
      if (sibling instanceof HTMLElement) result.push(sibling);
    }
    node = parent;
  }
  return result;
}

/** The FLIP scope of an element: the nearest `[data-flip-scope]`, else its scroll container. */
export function flipScopeOf(element: Element): Element | null {
  return element.closest("[data-flip-scope]") ?? scrollContainerOf(element);
}
