/**
 * The graph canvas (slide 06): owns the {@link GraphAdapter} lifecycle, the zoom stack in the
 * bottom-left corner and the keyboard walk. The Cytoscape instance stays behind the adapter so
 * tests can inject a fake (`adapterFactory`) and never render a real canvas; by default the
 * Cytoscape adapter is loaded lazily (`loadCytoscapeAdapter`, its own chunk).
 *
 * - Updates are batched through the adapter: new elements replace the old ones and the layout
 *   runs in the same effect, with animation disabled above `ANIMATE_NODE_THRESHOLD` nodes.
 * - Theme: the canvas is restyled with the tokens of the resolved theme (`useTheme()`) whenever
 *   it changes; positions are untouched (no layout run).
 * - Keyboard: the canvas is one tab stop; the arrow keys walk the papers by in-library citations
 *   (the centre first), naming the focused one (ring + label + a polite live region); Enter
 *   opens it in the sheet, Escape leaves the walk.
 * - What floats over the canvas (`covers`: the control capsule, the selected paper's sheet) is
 *   measured and handed to the adapter as edge bands: layouts, Fit and centring keep clear of it,
 *   and opening the sheet pans the selected paper and the centre out from under it.
 */

import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Maximize, Minus, Plus } from "lucide-react";

import type { GraphAdapter, GraphAdapterFactory, GraphLayoutName } from "@/graph/adapter";
import { coveredInsets, NO_INSETS, sameInsets, type Insets, type Rect } from "@/graph/viewport";
import { readGraphPalette } from "@/graph/graph-palette";
import { loadCytoscapeAdapter } from "@/graph/load-adapter";
import type { GraphElement, GraphNode } from "@/graph/mapping";
import { nodeDescription, walkOrder } from "@/routes/graph/graph-walk";
import { useReducedMotion } from "@/lib/motion";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";

/** Zoom step of the + / − buttons. */
const ZOOM_STEP = 1.25;

/** Pixels kept between the graph and what floats over it. */
const COVER_GAP = 12;
const NO_COVERS: readonly (HTMLElement | null)[] = [];

/** The element's box in page pixels from its layout offsets, ignoring transforms (a sheet sliding
 * in counts where it lands). Fixed elements (the portalled sheet) report window coordinates; the
 * full-bleed graph page does not scroll, so both agree. */
function layoutRect(element: HTMLElement): Rect {
  let left = 0;
  let top = 0;
  for (let node: Element | null = element; node instanceof HTMLElement; node = node.offsetParent) {
    left += node.offsetLeft;
    top += node.offsetTop;
  }
  return { left, top, width: element.offsetWidth, height: element.offsetHeight };
}

const ZOOM_BUTTON =
  "grid size-9 place-items-center text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 hover:text-ink focus-visible:bg-surface-2 focus-visible:text-ink [&_svg]:size-4";

export function GraphCanvas({
  elements,
  nodes,
  layout,
  animate,
  selectedId,
  centerId,
  onSelectNode,
  adapterFactory,
  large = false,
  covers = NO_COVERS,
  footer,
  className,
}: {
  elements: readonly GraphElement[];
  /** The papers on the canvas, for the keyboard walk. */
  nodes: readonly GraphNode[];
  layout: GraphLayoutName;
  animate: boolean;
  selectedId: string | null;
  /** Ego center paper id: the layout centers the initial viewport on it. */
  centerId?: string | null;
  onSelectNode: (nodeId: string | null) => void;
  /** Injectable so tests can pass a fake adapter instead of rendering a canvas; default: the
   * lazily loaded Cytoscape adapter. */
  adapterFactory?: GraphAdapterFactory;
  /** Many nodes: the adapter pans over a static texture. Read when the adapter is created. */
  large?: boolean;
  /** What floats over the canvas (the control capsule, the open sheet); keep the array stable. */
  covers?: readonly (HTMLElement | null)[];
  /** Shown next to the zoom stack (the counts line). */
  footer?: ReactNode;
  className?: string;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [adapter, setAdapter] = useState<GraphAdapter | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const handlerRef = useRef(onSelectNode);
  const selectedRef = useRef(selectedId);
  const largeRef = useRef(large);
  const { resolved } = useTheme();
  const reducedMotion = useReducedMotion();

  useEffect(() => {
    handlerRef.current = onSelectNode;
    selectedRef.current = selectedId;
  }, [onSelectNode, selectedId]);

  useEffect(() => {
    const container = containerRef.current;
    if (container == null) return;
    let disposed = false;
    let created: GraphAdapter | null = null;
    let disposeTap: (() => void) | null = null;
    const mount = (factory: GraphAdapterFactory) => {
      if (disposed) return;
      created = factory(container, { palette: readGraphPalette(), large: largeRef.current });
      disposeTap = created.onTapNode((nodeId) => handlerRef.current(nodeId));
      setAdapter(created);
    };
    if (adapterFactory != null) mount(adapterFactory);
    else
      loadCytoscapeAdapter().then(mount, () => {
        if (!disposed) setLoadFailed(true);
      });
    return () => {
      disposed = true;
      disposeTap?.();
      created?.destroy();
      setAdapter(null);
    };
  }, [adapterFactory]);

  // The theme's colours, read once the `dark` class matches the resolved theme.
  useEffect(() => {
    if (adapter == null) return;
    const root = document.documentElement;
    if (root.classList.contains("dark") === (resolved === "dark")) {
      adapter.setPalette(readGraphPalette(root));
      return;
    }
    const frame = requestAnimationFrame(() => adapter.setPalette(readGraphPalette(root)));
    return () => cancelAnimationFrame(frame);
  }, [adapter, resolved]);

  // The canvas edges hidden by what floats over it, re-measured when any of them resizes.
  const [occlusion, setOcclusion] = useState<Insets>(NO_INSETS);
  useEffect(() => {
    const container = containerRef.current;
    if (container == null) return;
    const floating = covers.filter((element): element is HTMLElement => element != null);
    const measure = () => {
      const next = coveredInsets(layoutRect(container), floating.map(layoutRect), COVER_GAP);
      setOcclusion((current) => (sameInsets(current, next) ? current : next));
    };
    measure();
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(measure) : null;
    observer?.observe(container);
    for (const element of floating) observer?.observe(element);
    window.addEventListener("resize", measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [covers]);

  // Before the layout effect, so a layout run in the same commit already fits beside the sheet.
  const reveal = useMemo(
    () => [selectedId, centerId ?? null].filter((id): id is string => id != null),
    [selectedId, centerId],
  );
  useEffect(() => {
    adapter?.setOcclusion(occlusion, { reveal, animate: !reducedMotion });
  }, [adapter, occlusion, reveal, reducedMotion]);

  useEffect(() => {
    if (adapter == null) return;
    adapter.setElements(elements);
    adapter.runLayout(layout, { animate, centerId: centerId ?? null });
    // New elements drop the selection: put it back.
    if (selectedRef.current != null) adapter.selectNode(selectedRef.current);
  }, [adapter, elements, layout, animate, centerId]);

  useEffect(() => {
    adapter?.selectNode(selectedId);
  }, [adapter, selectedId]);

  // Keyboard walk.
  const order = useMemo(() => walkOrder(nodes, centerId ?? null), [nodes, centerId]);
  const [walkIndex, setWalkIndex] = useState<number | null>(null);
  const walked = walkIndex != null ? (order[Math.min(walkIndex, order.length - 1)] ?? null) : null;

  useEffect(() => {
    adapter?.focusNode(walked?.id ?? null);
  }, [adapter, walked]);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (order.length === 0) return;
    const last = order.length - 1;
    const current = walkIndex ?? -1;
    let next: number;
    switch (event.key) {
      case "ArrowDown":
      case "ArrowRight":
        next = Math.min(last, current + 1);
        break;
      case "ArrowUp":
      case "ArrowLeft":
        next = Math.max(0, current - 1);
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = last;
        break;
      case "Enter":
      case " ":
        if (walked != null) {
          event.preventDefault();
          onSelectNode(walked.id);
        }
        return;
      case "Escape":
        if (walkIndex != null) setWalkIndex(null);
        return;
      default:
        return;
    }
    event.preventDefault();
    setWalkIndex(next);
  };

  return (
    <div className={cn("absolute inset-0", className)}>
      <div
        ref={containerRef}
        data-testid="graph-canvas"
        role="application"
        aria-roledescription="citation graph"
        aria-label={`Citation graph, ${nodes.length} ${nodes.length === 1 ? "paper" : "papers"}. Arrow keys walk the papers by citations, Enter opens one.`}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onBlur={() => setWalkIndex(null)}
        className={cn(
          // Sized by its parent (Cytoscape makes its container `position: relative`).
          "size-full bg-bg outline-none",
          // The deck's dotted paper (a static background; nothing animates).
          "bg-[radial-gradient(circle_at_1px_1px,var(--color-line)_1px,transparent_1.4px)] bg-size-[24px_24px]",
          "focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset",
        )}
      />
      {loadFailed && (
        <p role="alert" className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 rounded-lg bg-surface px-4 py-3 text-sm text-ink-2 shadow-md">
          The graph view could not be loaded. Reload the page to try again.
        </p>
      )}
      <p className="sr-only" aria-live="polite">
        {walked != null ? nodeDescription(walked) : ""}
      </p>
      <div className="pointer-events-none absolute bottom-4 left-4 z-10 flex items-end gap-3">
        <div
          role="group"
          aria-label="Zoom"
          className="pointer-events-auto flex flex-col overflow-hidden rounded-lg bg-surface shadow-md"
        >
          <button
            type="button"
            className={ZOOM_BUTTON}
            aria-label="Zoom in"
            onClick={() => adapter?.zoomBy(ZOOM_STEP, { animate: !reducedMotion })}
          >
            <Plus aria-hidden />
          </button>
          <button
            type="button"
            className={cn(ZOOM_BUTTON, "shadow-[inset_0_1px_0_var(--color-line)]")}
            aria-label="Zoom out"
            onClick={() => adapter?.zoomBy(1 / ZOOM_STEP, { animate: !reducedMotion })}
          >
            <Minus aria-hidden />
          </button>
          <button
            type="button"
            className={cn(ZOOM_BUTTON, "shadow-[inset_0_1px_0_var(--color-line)]")}
            aria-label="Fit to screen"
            onClick={() => adapter?.fit()}
          >
            <Maximize aria-hidden />
          </button>
        </div>
        {footer}
      </div>
    </div>
  );
}
