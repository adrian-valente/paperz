/**
 * The global search field (G3; sprint 5 A1: at the top of the sidebar, in the rail's search
 * popover, and in the narrow window's top bar). Enter navigates to `/search?q=…`; while on
 * `/search` the field shows the page's current query so the two stay in sync. The `/` shortcut
 * that focuses it lives in the app shell (`components/layout/use-shell-shortcuts.ts`), which
 * knows which field is on screen.
 */

import { useEffect, useRef, useState, type Ref } from "react";
import { useNavigate, useRouterState, useSearch } from "@tanstack/react-router";
import { Search } from "lucide-react";

import { cn } from "@/lib/utils";

export interface SearchBoxProps {
  inputRef?: Ref<HTMLInputElement>;
  className?: string;
  autoFocus?: boolean;
  /** After Enter navigated (e.g. to close the popover the field sits in). */
  onSubmitted?: () => void;
}

export function SearchBox({ inputRef, className, autoFocus = false, onSubmitted }: SearchBoxProps) {
  const navigate = useNavigate();
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const search = useSearch({ strict: false }) as Record<string, unknown>;
  const onSearchPage = pathname === "/search";
  const urlQ = typeof search.q === "string" ? search.q : "";

  const [value, setValue] = useState(onSearchPage ? urlQ : "");
  /** The q this field last navigated to; URL changes from elsewhere (the page, back/forward)
   * still sync the field, its own navigations don't fight the user's typing. */
  const lastNavigatedQ = useRef<string | null>(null);

  // On /search, follow external q changes (the page's debounced box, Enter here, history).
  useEffect(() => {
    if (!onSearchPage) return;
    if (urlQ !== lastNavigatedQ.current) setValue(urlQ);
  }, [onSearchPage, urlQ]);

  const submit = () => {
    const q = value.trim();
    lastNavigatedQ.current = q === "" ? null : q;
    void navigate({
      to: "/search",
      search: q === "" ? {} : { q },
      // Already on /search: replace, so Enter does not spam the history.
      replace: onSearchPage,
    });
    onSubmitted?.();
  };

  return (
    <div
      className={cn(
        "group/search relative flex h-(--height-control) items-center rounded-sm bg-surface shadow-xs",
        "focus-within:ring-2 focus-within:ring-ring/45",
        onSearchPage && "ring-2 ring-accent-text/80",
        className,
      )}
    >
      <Search className="pointer-events-none absolute left-2.5 size-3.5 text-ink-2" aria-hidden />
      <input
        ref={inputRef}
        type="search"
        value={value}
        autoFocus={autoFocus}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            submit();
          }
        }}
        placeholder="Search"
        aria-label="Search"
        aria-keyshortcuts="/"
        enterKeyHint="search"
        autoComplete="off"
        spellCheck={false}
        className={cn(
          "h-full w-full min-w-0 rounded-sm bg-transparent pr-8 pl-8 text-[0.84375rem] text-ink outline-none placeholder:text-ink-2",
          "[&::-webkit-search-cancel-button]:appearance-none",
        )}
      />
      <kbd
        aria-hidden
        className={cn(
          "pointer-events-none absolute right-2 inline-grid h-5 min-w-5 place-items-center rounded-xs px-1 font-sans text-[0.71875rem] font-semibold text-ink-2",
          "shadow-[inset_0_0_0_1px_var(--color-line-strong)] transition-opacity duration-(--duration-fast) group-focus-within/search:opacity-0",
        )}
      >
        /
      </kbd>
    </div>
  );
}
