# Reading Room: the chosen interface design (2026-12-07)

Design iteration D1 produced three proposals; the user chose **A · Reading Room**. This folder
holds proposal A only. The implementation plan is `planning/2026-12-07-sprint-5.md`.

> **A calm, editorial library: a quiet sidebar for places, and every paper reads as one column
> that unfolds only where you ask.**

## Decisions that override the mockups

| Mockup | Decision |
|---|---|
| Paper header: "type · year · venue" above the title (slides 04, 05, 13) | Eyebrow keeps the **type** (and the Seed mark) only. **Year · venue** go on their own line **below the authors** |
| "Previous / next in list" with J / K keycaps (slide 04) | **No on-screen previous/next control and no J/K hint.** J/K remain keyboard shortcuts, listed only in the keyboard help (`?`) |
| Ideas from proposals B and C cited in the D1 recommendation (command palette, compact table, inspector, cards) | Not adopted |

## Contents

| Path | What |
|---|---|
| `A-reading-room/NN-*.png` | The 13 slides (1600x1000 at 2x). Start with `01-concept.png` |
| `A-reading-room/tokens.css` | The design tokens (colours light and dark, type, spacing, radii, elevation, motion), already shaped for Tailwind v4 `@theme` |
| `A-reading-room/app.css` | The mockups' component styles: a reference for spacing and states, not production code |
| `A-reading-room/*.html`, `src/`, `build.mjs` | Sources of the slides |
| `inventory.md` | Every screen and piece of information of the product (123 items): each must stay reachable |
| `render/render.mjs` | Renders slide HTML to PNG with Playwright's Chromium (`frontend/node_modules`) |
| `_shared/` | Deck chrome and the sample-data loader |

The slides use real data from the live library (BERT, Freehand, library rows). Anything marked
"illustrative" on a slide is invented content; its layout is what counts. The signed-in user (Jane
Doe) and every note are placeholders, and one library row is a public paper standing in for a row
of the export that does not ship (`_shared/sample.mjs`). Rebuilding the HTML needs
the sample export (`SAMPLE_DATA=<path>`), which is not committed; rendering the committed HTML does
not.

## Slides

| # | Slide | Ideas |
|---|---|---|
| 01 | Concept: principles, tokens, motion | all |
| 02 / 03 | Library, light / dark | A1 source list, A5 exceptions-only list, filter pills |
| 04 | Paper page, default state (BERT) | A2 essentials header, A3 disclosure stack, A4 quiet status |
| 05 | Paper page, sections unfolded (Freehand) | A3 unfold, references with type segments and unresolved rows, context card |
| 06 | Graph | A9 control capsule, selected-paper sheet |
| 07 | Search | A8 Refine |
| 08 | Reader | A6 margin notes, thin toolbar |
| 09 | Labels and review page | A7 review as an article |
| 10 | Activity and the admin entry point | A10 step track, admin list inside Settings |
| 11 | Information map | where every inventory item lives, in how many clicks |
| 12 | Motion and performance | storyboards, durations, easing, performance rules |
| 13 | Narrow window | rail, drawer, single column at half a laptop screen |

## Ideas

| ID | Idea |
|---|---|
| A1 | Source list: 232 px sidebar with library presets and counts, label pools as disclosure groups, Graph, Activity with a live ring; Settings, user menu and attribution at the foot. 56 px rail; drawer under 900 px |
| A2 | Essentials header: type, serif title, authors, year · venue, one action row (Read, Graph, Note, More), TL;DR in 19 px serif, labels with + Add. Nothing else on arrival |
| A3 | Disclosure stack: everything else is one-line rows in three groups (Reading, Yours, Record) with live previews; rows unfold in place (FLIP, 240 ms), the open row's header sticks with Collapse |
| A4 | Quiet status: one status line only while something runs or fails; staleness is one amber dot on the affected row |
| A5 | Exceptions-only list: serif title and one meta line, grouped by day added; status, PDF and origin only when unusual |
| A6 | Margin notes: in the reader, each note sits in the margin level with its highlight |
| A7 | Review as an article: a label's review page typeset as an essay with citation hover cards |
| A8 | Refine: search mode, scope and filters folded into one disclosure |
| A9 | Control capsule: graph controls in one floating capsule, the selected paper in a sheet |
| A10 | Step track: the running queue item as a five-step track with elapsed time |
| A11 | Appearance: Light / Dark / Auto in the user menu |

## Rules every screen follows

- No information overload; essentials at zero clicks, everything else one or two clicks away with
  a count or preview, so the user knows what is behind it.
- Only `transform` and `opacity` animate (FLIP or clip + translate, never `height`); static
  shadows; no large blurs or `backdrop-filter` (one small blur on the graph capsule);
  `prefers-reduced-motion` turns every move into a short cross-fade.
- Fixed-height virtualized rows for long lists; skeletons, not spinners; reserved space so live
  updates never shift the layout; pdf.js and Cytoscape stay lazy-loaded.
- The Semantic Scholar attribution stays visible on every screen.
