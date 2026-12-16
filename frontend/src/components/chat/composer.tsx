/**
 * The chat composer (sprint 7): Enter sends, Shift+Enter is a newline; while a turn runs the
 * input is read-only (focus is kept, not dropped to the body) and a Stop button takes Send's
 * place — Stop is disabled until the turn's id is known (`turn.started` arrived). `onSend`
 * resolves whether the turn was accepted: on failure the draft is restored.
 */

import { SendHorizontal, Square } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function Composer({
  placeholder,
  running,
  sending,
  stopEnabled,
  onSend,
  onStop,
  className,
}: {
  placeholder: string;
  /** A turn runs: the input becomes read-only and Stop shows. */
  running: boolean;
  /** The send request is in flight. */
  sending: boolean;
  /** Stop is possible only once the turn's id is known. */
  stopEnabled: boolean;
  /** Resolves true when the turn was accepted (the draft is cleared); false restores it. */
  onSend: (content: string) => Promise<boolean> | boolean;
  onStop: () => void;
  className?: string;
}) {
  const [value, setValue] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const wasRunning = useRef(false);
  const locked = running || sending;
  const canSend = !locked && value.trim() !== "";

  // The turn ended: refocus the input only when the focus is on the body or inside the composer —
  // never steal it from another field the user is typing in.
  useEffect(() => {
    if (wasRunning.current && !running) {
      const active = document.activeElement;
      if (active === document.body || (rootRef.current !== null && rootRef.current.contains(active))) {
        textareaRef.current?.focus();
      }
    }
    wasRunning.current = running;
  }, [running]);

  const submit = () => {
    if (!canSend) return;
    const text = value;
    void Promise.resolve(onSend(text)).then((accepted) => {
      if (accepted) setValue("");
    });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault(); // Enter sends; Shift+Enter keeps the newline
      submit();
    }
  };

  return (
    <div
      ref={rootRef}
      className={cn("flex items-end gap-2 rounded-lg border border-line bg-surface p-2", className)}
      data-testid="chat-composer"
    >
      <textarea
        ref={textareaRef}
        aria-label="Message"
        rows={2}
        value={value}
        placeholder={placeholder}
        readOnly={locked}
        aria-disabled={locked}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={onKeyDown}
        className="max-h-40 min-h-9 flex-1 resize-y rounded-md bg-transparent px-2 py-1.5 text-[0.9375rem] leading-[22px] text-ink outline-none placeholder:text-ink-3 focus-visible:ring-2 focus-visible:ring-ring/50 aria-disabled:opacity-50"
      />
      {running ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onStop}
          disabled={!stopEnabled}
          aria-label="Stop the answer"
          title={stopEnabled ? "Stop" : "Waiting for the turn to start…"}
          data-testid="chat-stop"
        >
          <Square aria-hidden />
          Stop
        </Button>
      ) : (
        <Button
          type="button"
          size="sm"
          onClick={submit}
          disabled={!canSend}
          aria-label="Send message"
          title="Send (Enter)"
          data-testid="chat-send"
        >
          <SendHorizontal aria-hidden />
          Send
        </Button>
      )}
    </div>
  );
}
