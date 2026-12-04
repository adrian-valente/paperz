/**
 * The global search box in the app header (objective 4): a compact input that `/` focuses from
 * anywhere (unless the keypress happens inside an input/textarea/select or a contenteditable
 * element), Enter navigates to `/search?q=…`, and — while on `/search` — shows the page's current
 * query so the box and the page stay in sync.
 */

import { useEffect, useRef, useState } from "react";
import { useNavigate, useRouterState, useSearch } from "@tanstack/react-router";
import { Search } from "lucide-react";

import { Input } from "@/components/ui/input";

/** True when the event target is a place where "/" must keep its default meaning. */
function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export function HeaderSearchBox() {
  const navigate = useNavigate();
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const search = useSearch({ strict: false }) as Record<string, unknown>;
  const onSearchPage = pathname === "/search";
  const urlQ = typeof search.q === "string" ? search.q : "";

  const [value, setValue] = useState(onSearchPage ? urlQ : "");
  const inputRef = useRef<HTMLInputElement>(null);
  /** The q this box last navigated to; URL changes from elsewhere (the page, back/forward)
   * still sync the box, own navigations don't fight the user's typing. */
  const lastNavigatedQ = useRef<string | null>(null);

  // On /search, follow external q changes (the page's debounced box, header Enter, history).
  useEffect(() => {
    if (!onSearchPage) return;
    if (urlQ !== lastNavigatedQ.current) setValue(urlQ);
  }, [onSearchPage, urlQ]);

  // The "/" shortcut: focus the box from anywhere.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
      if (isTypingTarget(event.target)) return;
      event.preventDefault();
      inputRef.current?.focus();
      inputRef.current?.select();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const submit = () => {
    const q = value.trim();
    lastNavigatedQ.current = q === "" ? null : q;
    void navigate({
      to: "/search",
      search: q === "" ? {} : { q },
      // Already on /search: replace, so Enter does not spam the history.
      replace: onSearchPage,
    });
  };

  return (
    <div className="relative w-full max-w-md">
      <Search
        className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
        aria-hidden
      />
      <Input
        ref={inputRef}
        type="text"
        value={value}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            submit();
          }
        }}
        placeholder="Search papers, passages, annotations…"
        aria-label="Search"
        className="h-9 pl-8 pr-8"
      />
      <kbd className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 rounded border bg-muted px-1.5 text-xs text-muted-foreground">
        /
      </kbd>
    </div>
  );
}
