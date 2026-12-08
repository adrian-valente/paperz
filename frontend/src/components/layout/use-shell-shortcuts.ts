/**
 * The shell's global shortcuts: `/` focuses search, `?` opens the keyboard help, ⌘\ (Ctrl+\)
 * shows or hides the sidebar. `/` and `?` keep their meaning while typing in a field or with a
 * modifier; a handler that already called `preventDefault()` wins.
 */

import { useEffect, useRef } from "react";


/** True when the event target is a place where a typed character must keep its meaning. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export interface ShellShortcutHandlers {
  onSearch: () => void;
  onHelp: () => void;
  onToggleSidebar: () => void;
}

export function useShellShortcuts(handlers: ShellShortcutHandlers): void {
  const handlersRef = useRef(handlers);
  useEffect(() => {
    handlersRef.current = handlers;
  });

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing) return;
      if (event.key === "\\" && (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey) {
        event.preventDefault();
        handlersRef.current.onToggleSidebar();
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (isTypingTarget(event.target)) return;
      if (event.key === "/") {
        event.preventDefault();
        handlersRef.current.onSearch();
      } else if (event.key === "?") {
        event.preventDefault();
        handlersRef.current.onHelp();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
