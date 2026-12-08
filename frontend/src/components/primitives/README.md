# Primitives (sprint 5, Reading Room)

The building blocks every sprint-5 screen uses, on the theme in `src/index.css`. Each one is
typed, unit-tested next to its file, works in light and dark, and honours
`prefers-reduced-motion`. See them all, in both themes, with the screenshot harness:
`node frontend/scripts/shots/shoot.mjs --port 5191 --routes primitives,primitives-sheet`
(`frontend/scripts/shots/README.md`).

Design source: `docs/design/2026-12-07-reading-room/` (slides, `tokens.css`, `app.css`). The
README there lists the decisions that override the mockups.

## Tokens: deck name → Tailwind

Every token of the deck's `tokens.css` is a Tailwind theme value under its own name:

| Deck (`tokens.css`, `app.css`) | In the app |
|---|---|
| `--color-bg`, `--color-sidebar`, `--color-surface`, `--color-surface-2`, `--color-surface-sunk` | `bg-bg`, `bg-sidebar`, `bg-surface`, `bg-surface-2`, `bg-surface-sunk` |
| `--color-ink`, `--color-ink-2`, `--color-ink-3` (icons and rules only, never text) | `text-ink`, `text-ink-2`, `text-ink-3` |
| `--color-line`, `--color-line-strong` | `border-line`, `border-line-strong` |
| **`--color-accent` (the green fill)** | **`bg-primary` + `text-primary-foreground`** (see below) |
| `--color-accent-hover`, `--color-on-accent` | `bg-accent-hover`, `text-on-accent` |
| `--color-accent-text` (links), `--color-accent-soft`, `--color-accent-ink` | `text-accent-text`, `bg-accent-soft`, `text-accent-ink` |
| `--color-amber`, `--color-amber-ink`, `--color-amber-soft` | `bg-amber`, `text-amber-ink`, `bg-amber-soft` |
| `--color-danger`, `--color-danger-soft` | `text-danger`, `bg-danger-soft` |
| `--color-focus`, `--color-scrim` | `ring-focus`, `bg-scrim` |
| `--color-type-<key>` (7 types + `none`) | `text-type-method`, `bg-type-theory`… |
| `--color-cite-<key>` (7 citation types) | `bg-cite-builds-on`… |
| `--color-hl-<colour>` (annotation swatches) | `bg-hl-yellow`… |
| `--font-sans`, `--font-serif`, `--font-mono` (no web fonts) | `font-sans`, `font-serif`, `font-mono` |
| `--text-2xs`, `xs`, `sm` (13), `base` (15), `reading` (17), `lead` (19), `page` (28), `title` (31) | `text-2xs` … `text-title` (with their line heights) |
| `--radius-xs` 5, `sm` 8, `md` 10, `lg` 14, `xl` 20 | `rounded-xs` … `rounded-xl` |
| `--shadow-xs` … `--shadow-lg` (hairline + drop, swapped in dark) | `shadow-xs` … `shadow-lg` |
| `--ease-out`, `--ease-in-out` | `ease-out`, `ease-in-out` |
| `--tracking-caps`, small-caps label | `tracking-caps`; the `caps` utility (11/14, 600, uppercase, ink-2) |
| `--width-sidebar` 232, `--width-rail` 56, `--width-column` 700, `--height-row` 52, `--height-list-row` 60, `--height-control` 32 | arbitrary values: `w-(--width-sidebar)`, `h-(--height-row)` |
| `--duration-fast` 120, `--duration-base` 180, `--duration-unfold` 240, `--duration-page` 200, `--duration-exit` 120 | `duration-(--duration-unfold)`; in JS `DURATION` from `@/lib/motion` |

**The one rename.** `accent` already means shadcn's hover/highlight surface (ghost buttons, menu
items, skeletons of `components/ui`, which must stay unedited), so `bg-accent` is the deck's
`surface-2`. The deck's green fill is `primary`. Text in `text-primary` turns into the AA link
green (`accent-text`) in dark; prefer `text-accent-text` for links in new code.

shadcn variables map onto the tokens (`--background` = bg, `--card` = surface, `--popover` =
surface in light and a raised surface one step above the cards in dark, `--muted` = surface-sunk,
`--muted-foreground` = ink-2, `--secondary`/`--accent` = surface-2, `--border` = line, `--input` =
line-strong, `--ring` = accent-text, `--destructive` = danger), so every `components/ui` component
follows the theme. In dark, inside anything filled with `bg-popover` (menus, popovers, selects,
hover cards), `surface`, `surface-2`/`accent` and the hairlines (`line`/`border`) step up with the
raised fill, so hovered items, raised segments and separators stay visible; and the destructive
fill of shadcn buttons and badges is a deeper red than `danger` (white text at 4.5:1 or more),
while `text-destructive` keeps `danger`. Where a shadcn component draws a border, its
shadow drops the hairline ring (no double edge); cards use the 14 px radius; the sheet and dialog
scrims use `--color-scrim`.

In canvas code (Cytoscape), read a token with
`getComputedStyle(document.documentElement).getPropertyValue("--color-type-method")` and listen
to theme changes with `useTheme()`.

## Theme — `@/lib/theme`

```tsx
const { preference, resolved, setPreference } = useTheme(); // "light" | "dark" | "auto"; "light" | "dark"
```

Stored in `localStorage["paperz.theme"]`; `auto` follows `prefers-color-scheme` live; other tabs
follow through the `storage` event. The inline script in `index.html` applies the class `dark` on
`<html>` before first paint (no flash); `lib/theme.ts` takes over when the app loads. No provider
is needed. The switch is `AppearanceMenuGroup` in the user menu.

## Motion — `@/lib/motion`

`DURATION`, `EASING`, `DISTANCE`, `LIFT_SCALE`, `prefersReducedMotion()`, `useReducedMotion()`,
`motionDuration(kind)` (120 ms under reduced motion). Rules: only `transform` and `opacity`
animate; no height transitions; shadows never animate; no `backdrop-filter` (one small blur on the
graph capsule). In CSS, `motion-safe:` / `motion-reduce:` variants; `index.css` already removes
the travel of shadcn's enter/exit animations (dialogs, menus, popovers, sheets) under reduced
motion, leaving a 120 ms fade.

## DisclosureGroup / DisclosureRow — `./disclosure-row`

The paper page's stack (slides 04, 05). A row unfolds in place: FLIP on the rows below and a fade
+ 6 px rise of the panel (240 ms), collapse 180 ms; while open its header sticks to the top of the
scroll container with "Collapse"; Esc in an open row collapses it and refocuses its header. The
panel renders on first open, then stays mounted (hidden while closed).

```tsx
<DisclosureGroup label="Reading">
  <DisclosureRow
    id="references"
    rememberScope={`paper:${paper.id}`}     // remembered open state, per paper
    icon={<Link2 />}
    title="References"
    preview="59 in library · 4 unresolved"  // shown while closed; `serifPreview` for prose
    count={63}
    stale={stale ? "Citation types out of date" : false}
  >
    <ReferencesPanel paperId={paper.id} />
  </DisclosureRow>
</DisclosureGroup>
```

- Remembered state: `localStorage["paperz.disclosure.v1"]`, per scope and row id, the 100 most
  recently changed scopes (papers) kept. Rows re-read it when `rememberScope` changes (J/K to the
  next paper in the same component).
- Controlled: `open` + `onOpenChange`. `panelVariant="wide"` drops the icon indent (lists).
- Sticky offset: set `--disclosure-sticky-top` on an ancestor when a sticky bar sits above. The
  shell sets it to 52 px under the narrow window's sticky top bar (`AppShell`).
- Inner widgets that use Esc themselves should `preventDefault()` (Radix does).
- FLIP moves the following siblings up to the nearest `[data-flip-scope]` or scroll container;
  put `data-flip-scope` on the paper column if the page scrolls the window.
- Accessible: the header is a button inside a heading (`h3`; groups are `h2` sections), named by
  the title (+ the stale label), described by the preview and count.

## FilterPill — `./filter-pill`

```tsx
<FilterPill label="Type">{/* picker in a popover */}<TypePicker /></FilterPill>
<FilterPill label="Origin" value="Seeds" onClear={() => setOrigin(null)}><OriginPicker /></FilterPill>
<FilterPill label="Seeds" onClick={toggleSeeds} />   // no popover: a plain button
```

Inactive: surface pill with a chevron. Active: green "Label: value ×" pill (a `group` named
"Origin filter"; the × is "Remove Origin filter"). `open`/`onOpenChange` control the popover.

## SegmentedControl — `./segmented-control`

```tsx
<SegmentedControl
  aria-label="Citation type"
  value={segment}
  onValueChange={setSegment}
  options={[{ value: "all", label: "All", count: 30 }, { value: "unresolved", label: "Unresolved", count: 9 }]}
/>
```

A `radiogroup` (Radix ToggleGroup): arrow keys move, the choice is never cleared. `fill` shares
the full width.

## StatusDot / StaleDot — `./status-dot`

`<StatusDot tone="amber" | "accent" | "danger" | "muted" label? hollow? />`: a 7 px dot, decorative
without `label`, an image named `label` with it. `<StaleDot label="Citation types out of date" />`
is the single amber dot of A4.

## TypeTag — `./type-tag` (and `./paper-type-tokens`)

```tsx
<TypeTag type={paper.primary_type} stale={hasStaleOutput} />   // "● Method"; null → "○ Not classified"
<TypeTag type={type} full />                                    // "● Method / tool / algorithm"
```

The dot takes `--color-type-<key>`; custom keys fall back to `paper-type-colors.ts`. Always with
its word. `paperTypeTokenColor(key)` and `shortPaperTypeLabel(key, name)` are exported.
`PaperTypeBadge` (`components/papers/type-badge.tsx`) is the paper-page form (full name, ink).

## Skeletons — `./skeletons`

`SkeletonList rows label`, `SkeletonListRow`, `SkeletonPaperHeader`, `SkeletonDisclosureGroup
rows`, `SkeletonDisclosureRow`, `SkeletonBlock`. Each reserves the final layout's height (60 px
list rows, 52 px disclosure rows, the A2 header) so nothing shifts when data arrives; one opacity
pulse per skeleton, off under reduced motion; a `status` region named "Loading …".

## SideSheet — `./side-sheet` (on shadcn `components/ui/sheet`)

```tsx
<SideSheet open={open} onOpenChange={setOpen} eyebrow={<TypeTag type={t} />} title={paper.title}>
  …
</SideSheet>
<SideSheet variant="drawer" open={open} onOpenChange={setOpen} title="Navigation" hideTitle>
  <Sidebar />
</SideSheet>
```

`floating` (graph sheet, slide 06): content-height card at the top right, 24 px slide + fade,
not modal (no scrim, the canvas stays interactive); `side="bottom"` docks it to the bottom of the
window (the graph under 900 px). `drawer` (narrow window, slide 13): full-height left panel over
the scrim, modal. Passthroughs to the Radix content: `onInteractOutside` (`preventDefault()` keeps
the sheet open on outside clicks), `onOpenAutoFocus` (`preventDefault()` leaves the focus where it
is), `onClickCapture`, `testId`; `closeLabel` names the close button. `description` is a block
under the title (several lines allowed) and the sheet's accessible description. The floating
sheet sits on the popover surface (one step above the cards in dark) and always ends above the
attribution line the shell draws under a full-bleed page (`--shell-bottom-inset`, 28 px in the
rail and drawer layouts, else 0).

## useWindowedList — `./use-windowed-list`

```tsx
const list = useWindowedList({ count: items.length, rowHeight: 60, scrollPaddingTop: 52 });
<div role="list" aria-label="Papers" {...list.listProps}>
  {list.rows.map(({ index }) => (
    <Row role="listitem" key={items[index].id} {...list.getRowProps(index)} item={items[index]} />
  ))}
</div>
```

Fixed row height, overscan (default 6), inside any scroll container (auto-detected, or
`scrollElement`), even below other content. Keyboard: rows are a roving tab stop; ↑/↓, Home/End,
PageUp/PageDown move focus and scroll the row into view (`scrollPaddingTop` keeps it clear of a
sticky header; the scroll container's own `scroll-padding-top` is added, which is how the narrow
window's sticky top bar is cleared). `scrollToIndex(i, { align })`, `focusIndex(i)`. Rows must keep the given `style`
(absolute top/height). Pure helpers `computeRange` and `scrollDeltaForRow` are exported.

## useFlip — `./use-flip` (and `./dom`)

```tsx
const flip = useFlip();
flip.capture(followingElements(el, flipScopeOf(el)), { duration: DURATION.unfold }); // before the change
setOpen(true); // plays after the re-render, before paint
```

`captureRects` + `playFlip` for non-hook use; a no-op under reduced motion; moves longer than the
window start a window away; a new FLIP on an element cancels the running one.

## AppearanceMenuGroup — `./appearance-menu`

The theme item of the user menu: "Appearance" over Light / Dark / Auto (`menuitemradio`s), the
current choice raised, "System: Dark" under Auto; the menu stays open on a change. Render it
inside a `DropdownMenuContent`.

## Testing

jsdom has no layout and no Web Animations: `./test-geometry` gives elements rectangles
(`setRect`), records `element.animate()` calls (`recordAnimations`) and stubs reduced motion.
Prefer roles and accessible names in tests.
