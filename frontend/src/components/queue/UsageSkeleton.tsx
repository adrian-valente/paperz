/**
 * The Usage view's placeholder while its code (and chart library) loads: the Activity page's
 * Suspense fallback, in the view's final layout (range control, section title, four numbers,
 * the chart card). Kept out of `UsageView.tsx` so the lazy chunk stays lazy.
 */

import { SkeletonBlock } from "@/components/primitives/skeletons";

export function UsageSkeleton() {
  return (
    <div role="status" aria-label="Loading usage" className="flex flex-col gap-9 motion-safe:animate-pulse">
      <SkeletonBlock className="h-8 w-72" />
      <div className="flex flex-col gap-4">
        <SkeletonBlock className="h-4 w-24" />
        <div className="grid grid-cols-2 gap-6 px-1 sm:grid-cols-4">
          {[0, 1, 2, 3].map((index) => (
            <div key={index} className="flex flex-col gap-2">
              <SkeletonBlock className="h-5 w-16" />
              <SkeletonBlock className="h-2.5 w-20" />
            </div>
          ))}
        </div>
        <div className="h-[15rem] rounded-lg bg-surface shadow-sm" />
      </div>
    </div>
  );
}
