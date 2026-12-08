/**
 * The page turn (slide 12): when the path changes, the content area fades in while rising 6 px
 * (200 ms, ease-out); under reduced motion a plain 120 ms fade. Only `opacity` and `transform`
 * animate (WAAPI on this wrapper, no re-mount of the page), and the sidebar never moves. Query
 * and hash changes (filters, anchors) do not turn the page. The first render does not animate.
 * `fill`: the wrapper fills the content area (full-bleed pages).
 */

import { useRouterState } from "@tanstack/react-router";
import { useLayoutEffect, useRef, type ReactNode } from "react";

import { DURATION, EASING, prefersReducedMotion } from "@/lib/motion";
import { cn } from "@/lib/utils";

export const PAGE_RISE_PX = 6;

export function PageTransition({ children, fill = false }: { children: ReactNode; fill?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const previous = useRef(pathname);

  useLayoutEffect(() => {
    if (previous.current === pathname) return;
    previous.current = pathname;
    const element = ref.current;
    if (element === null || typeof element.animate !== "function") return;
    const reduced = prefersReducedMotion();
    const animation = element.animate(
      reduced
        ? [{ opacity: 0 }, { opacity: 1 }]
        : [
            { opacity: 0, transform: `translateY(${PAGE_RISE_PX}px)` },
            { opacity: 1, transform: "translateY(0)" },
          ],
      {
        duration: reduced ? DURATION.fast : DURATION.page,
        easing: reduced ? EASING.linear : EASING.out,
      },
    );
    return () => animation.cancel();
  }, [pathname]);

  return (
    <div ref={ref} data-page-transition="" className={cn("min-w-0", fill && "flex min-h-0 flex-1 flex-col")}>
      {children}
    </div>
  );
}
