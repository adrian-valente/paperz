/**
 * The small live ring of A1/A4 (slides 02, 10, 12): a partial green arc on a hairline track,
 * turning slowly while something runs. Only `transform` animates; under reduced motion it
 * stands still. Decorative: say what it means in text next to it (or `aria-describedby`).
 */

import { cn } from "@/lib/utils";

export function LiveRing({ size = 14, className }: { size?: number; className?: string }) {
  const radius = size / 2 - 1.75;
  const circumference = 2 * Math.PI * radius;
  const centre = size / 2;
  return (
    <svg
      aria-hidden
      data-live-ring=""
      width={size}
      height={size}
      viewBox={`0 0 ${size} ${size}`}
      className={cn("shrink-0 motion-safe:animate-[spin_1.6s_linear_infinite]", className)}
    >
      <circle cx={centre} cy={centre} r={radius} fill="none" stroke="var(--color-line-strong)" strokeWidth={2} />
      <circle
        cx={centre}
        cy={centre}
        r={radius}
        fill="none"
        stroke="var(--color-accent-text)"
        strokeWidth={2}
        strokeLinecap="round"
        strokeDasharray={`${(circumference * 0.62).toFixed(2)} ${circumference.toFixed(2)}`}
        transform={`rotate(-90 ${centre} ${centre})`}
      />
    </svg>
  );
}
