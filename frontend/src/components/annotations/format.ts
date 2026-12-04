/**
 * Relative-time display for annotations ("5 min ago"; planning T47). `now` is injectable so
 * tests are deterministic.
 */

/** ISO datetime → "just now" / "N min ago" / "N h ago" / "N d ago", then the localized date. */
export function formatRelativeTime(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const seconds = Math.max(0, Math.floor((now.getTime() - date.getTime()) / 1000));
  if (seconds < 45) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} d ago`;
  return date.toLocaleDateString();
}

/** Note preview length in the overlay's hover tooltip. */
const TOOLTIP_NOTE_MAX = 200;

/**
 * `author — note preview` for the overlay's hover tooltip, the note truncated to ~200 chars.
 */
export function annotationTooltip(annotation: {
  author: { name: string };
  note_md: string | null;
}): string {
  const note = annotation.note_md ?? "";
  const preview = note.length > TOOLTIP_NOTE_MAX ? `${note.slice(0, TOOLTIP_NOTE_MAX - 1)}…` : note;
  return `${annotation.author.name}${preview !== "" ? ` — ${preview}` : ""}`;
}
