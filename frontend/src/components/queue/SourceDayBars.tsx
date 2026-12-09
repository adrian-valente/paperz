/**
 * A source's requests per day as a small bar sparkline (sprint 5 S2): one bar per day of the
 * range, scaled to the source's busiest day, the day's errors and rate-limited answers stacked
 * on top in amber. Plain SVG on the theme tokens (no chart library, no animation); each bar has a
 * native tooltip with the day's numbers.
 */

import { shortDay } from "@/components/admin/usage-range";
import type { SourceUsageDay } from "@/components/queue/usage-api";
import { formatCount } from "@/components/queue/usage-format";

const WIDTH = 88;
const HEIGHT = 22;
/** A day with requests is never thinner than this, so a quiet day still shows. */
const MIN_BAR = 1.5;

function dayTitle(day: string, point: SourceUsageDay | undefined): string {
  if (point === undefined) return `${shortDay(day)}: no request`;
  const parts = [`${formatCount(point.requests)} request${point.requests === 1 ? "" : "s"}`];
  if (point.cache_hits > 0) parts.push(`${formatCount(point.cache_hits)} from the cache`);
  if (point.errors > 0) parts.push(`${formatCount(point.errors)} error${point.errors === 1 ? "" : "s"}`);
  if (point.rate_limited > 0) parts.push(`${formatCount(point.rate_limited)} rate-limited`);
  return `${shortDay(day)}: ${parts.join(", ")}`;
}

export function SourceDayBars({
  days,
  points,
  source,
}: {
  /** Every day of the range, oldest first. */
  days: readonly string[];
  /** The source's days with events (any order). */
  points: readonly SourceUsageDay[];
  /** The source's display name, for the accessible label. */
  source: string;
}) {
  const byDay = new Map(points.map((point) => [point.day, point]));
  const peak = days.reduce<{ day: string; requests: number } | null>((best, day) => {
    const requests = byDay.get(day)?.requests ?? 0;
    return requests > 0 && (best === null || requests > best.requests) ? { day, requests } : best;
  }, null);
  const label =
    peak === null
      ? `${source}: no request on these ${days.length} days`
      : `${source}: requests per day over ${days.length} days, at most ${formatCount(peak.requests)} on ${shortDay(peak.day)}`;
  const count = Math.max(1, days.length);
  const gap = count <= 10 ? 3 : count <= 31 ? 1 : 0;
  const barWidth = Math.max(0.5, (WIDTH - gap * (count - 1)) / count);
  const scale = peak === null ? 0 : (HEIGHT - 1) / peak.requests;

  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
      width={WIDTH}
      height={HEIGHT}
      className="block shrink-0 overflow-visible"
    >
      <line x1={0} x2={WIDTH} y1={HEIGHT - 0.5} y2={HEIGHT - 0.5} className="stroke-line" strokeWidth={1} />
      {days.map((day, index) => {
        const point = byDay.get(day);
        const requests = point?.requests ?? 0;
        const x = index * (barWidth + gap);
        const total = requests > 0 ? Math.max(MIN_BAR, requests * scale) : 0;
        const problems = Math.min(requests, (point?.errors ?? 0) + (point?.rate_limited ?? 0));
        const problemHeight = requests > 0 ? (total * problems) / requests : 0;
        return (
          <g key={day}>
            <title>{dayTitle(day, point)}</title>
            {/* A full-height transparent hit area, so the tooltip shows on quiet days too. */}
            <rect x={x} y={0} width={barWidth} height={HEIGHT} fill="transparent" />
            {total > 0 && (
              <rect x={x} y={HEIGHT - total} width={barWidth} height={total} rx={Math.min(1, barWidth / 2)} className="fill-accent-text/60" />
            )}
            {problemHeight > 0 && (
              <rect x={x} y={HEIGHT - total} width={barWidth} height={problemHeight} rx={Math.min(1, barWidth / 2)} className="fill-amber" />
            )}
          </g>
        );
      })}
    </svg>
  );
}
