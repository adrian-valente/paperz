/**
 * The live answer (S7, performance): finished Markdown blocks are memoized (split at blank lines
 * outside fences, lists and tables — `chat-blocks.ts`), so a delta re-parses only the growing
 * tail; past ~8k characters the tail re-renders are throttled to at most one per 100 ms.
 * Rendered HTML is identical to whole-content rendering (citations, the general-knowledge callout).
 */

import { memo, useEffect, useMemo, useRef, useState } from "react";

import { MarkdownBody } from "@/components/chat/chat-markdown";
import { splitMarkdownBlocks } from "@/components/chat/chat-blocks";
import type { ChatCitationOut } from "@/components/chat/chat-api";

/** Past this answer length, throttle tail re-renders to one per interval. */
const THROTTLE_THRESHOLD_CHARS = 8000;
/** Tail re-render interval once throttled, ms. */
const THROTTLE_INTERVAL_MS = 100;

const MemoTail = memo(function MemoTail({
  content,
  citations,
}: {
  content: string;
  citations: Record<string, ChatCitationOut> | null;
}) {
  return <MarkdownBody content={content} citations={citations} />;
});

const MemoBlock = memo(function MemoBlock({
  content,
  citations,
}: {
  content: string;
  citations: Record<string, ChatCitationOut> | null;
}) {
  // No wrapper div: the blocks render inside LiveAnswer's single typography div, so the HTML is
  // identical to whole-content rendering.
  return <MarkdownBody content={content} citations={citations} />;
});

export function LiveAnswer({
  content,
  citations,
}: {
  content: string;
  citations: Record<string, ChatCitationOut> | null;
}) {
  const blocks = useMemo(() => splitMarkdownBlocks(content), [content]);
  const tail = blocks.length > 0 ? blocks[blocks.length - 1]! : "";
  const finished = blocks.slice(0, -1);

  // Throttle the tail to one re-render per interval once the answer is long. The state is
  // only ever set from a timer callback; below the threshold the tail renders unthrottled.
  const [throttledTail, setThrottledTail] = useState<string | null>(null);
  const lastRenderRef = useRef(0);
  useEffect(() => {
    if (content.length <= THROTTLE_THRESHOLD_CHARS) return;
    const elapsed = Date.now() - lastRenderRef.current;
    const delay = Math.max(0, THROTTLE_INTERVAL_MS - elapsed);
    const timer = setTimeout(() => {
      lastRenderRef.current = Date.now();
      setThrottledTail(tail);
    }, delay);
    return () => clearTimeout(timer);
  }, [tail, content.length]);
  // Use the throttled tail only while it is still a prefix of the current tail — otherwise the
  // old tail would show twice (the finished block plus the stale tail) for up to one interval.
  const displayTail =
    throttledTail !== null && content.length > THROTTLE_THRESHOLD_CHARS && tail.startsWith(throttledTail)
      ? throttledTail
      : tail;

  return (
    <div className="min-w-0 text-[0.9375rem] leading-[22px] text-ink">
      {finished.map((block, index) => (
        <MemoBlock key={index} content={block} citations={citations} />
      ))}
      <MemoTail content={displayTail} citations={citations} />
    </div>
  );
}
