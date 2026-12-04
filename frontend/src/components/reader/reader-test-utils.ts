/**
 * DOM stubs and helpers for the reader component tests (jsdom has no layout, no canvas, and no
 * IntersectionObserver/ResizeObserver): `installReaderDomStubs()` provides the two observers —
 * the IntersectionObserver stub reports the pages in `pdfjsFake.visiblePages` (all by default),
 * the ResizeObserver stub reports `pdfjsFake.containerWidth` — plus `scrollIntoView`. The pdf.js
 * module itself is faked with `pdfjs-fake.tsx` via `vi.mock("@/lib/pdfjs", …)`.
 */

import { pdfjsFake } from "@/components/reader/pdfjs-fake";

interface FakeObserverEntry {
  target: Element;
  isIntersecting: boolean;
  contentRect: { width: number; height: number };
}

type FakeObserverCallback = (entries: FakeObserverEntry[], observer: unknown) => void;

class FakeIntersectionObserver {
  private readonly callback: FakeObserverCallback;

  constructor(callback: FakeObserverCallback) {
    this.callback = callback;
  }

  observe(element: Element): void {
    const page = Number((element as HTMLElement).dataset?.readerPage);
    const visible = pdfjsFake.visiblePages == null || pdfjsFake.visiblePages.has(page);
    const entry: FakeObserverEntry = {
      target: element,
      isIntersecting: visible,
      contentRect: { width: 0, height: 0 },
    };
    queueMicrotask(() => this.callback([entry], this));
  }

  unobserve(): void {}
  disconnect(): void {}
  takeRecords(): FakeObserverEntry[] {
    return [];
  }
}

class FakeResizeObserver {
  private readonly callback: FakeObserverCallback;

  constructor(callback: FakeObserverCallback) {
    this.callback = callback;
  }

  observe(element: Element): void {
    const entry: FakeObserverEntry = {
      target: element,
      isIntersecting: true,
      contentRect: { width: pdfjsFake.containerWidth, height: 600 },
    };
    queueMicrotask(() => this.callback([entry], this));
  }

  unobserve(): void {}
  disconnect(): void {}
}

export function installReaderDomStubs(): void {
  window.HTMLElement.prototype.scrollIntoView = () => {};
  // jsdom does no layout; make sure assigned scrollTop values stick (the viewer scrolls by
  // setting scrollTop and tests read it back).
  const probe = document.createElement("div");
  probe.scrollTop = 42;
  if (probe.scrollTop !== 42) {
    const store = new WeakMap<Element, number>();
    Object.defineProperty(window.HTMLElement.prototype, "scrollTop", {
      configurable: true,
      get(this: Element): number {
        return store.get(this) ?? 0;
      },
      set(this: Element, value: number): void {
        store.set(this, value);
      },
    });
  }
  // Always install the functional fakes: other test helpers (e.g. installDomStubs) may have
  // installed no-op observers first, and the viewer needs the width / visibility callbacks.
  window.IntersectionObserver = FakeIntersectionObserver as unknown as typeof IntersectionObserver;
  window.ResizeObserver = FakeResizeObserver as unknown as typeof ResizeObserver;
}
