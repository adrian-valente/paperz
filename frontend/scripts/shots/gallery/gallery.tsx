/**
 * The gallery page's content: the primitives of `src/components/primitives` and the unedited
 * shadcn components on the Reading Room tokens (see main.tsx).
 */

import { BookOpen, FileText, Highlighter, Link2, NotebookPen, Quote, Undo2 } from "lucide-react";
import { useState, type ReactNode } from "react";

import { DisclosureGroup, DisclosureRow } from "@/components/primitives/disclosure-row";
import { FilterPill } from "@/components/primitives/filter-pill";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { SideSheet } from "@/components/primitives/side-sheet";
import {
  SkeletonDisclosureGroup,
  SkeletonList,
  SkeletonPaperHeader,
} from "@/components/primitives/skeletons";
import { StaleDot, StatusDot } from "@/components/primitives/status-dot";
import { TOKEN_PAPER_TYPES } from "@/components/primitives/paper-type-tokens";
import { TypeTag } from "@/components/primitives/type-tag";
import { useWindowedList } from "@/components/primitives/use-windowed-list";
import { LabelChips } from "@/components/papers/label-chips";
import { PaperTypeBadge } from "@/components/papers/type-badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTheme } from "@/lib/theme";

const SURFACES = ["bg", "sidebar", "surface", "surface-2", "surface-sunk", "accent-soft", "amber-soft", "danger-soft"];
const INKS = ["ink", "ink-2", "accent-text", "accent-ink", "amber-ink", "danger"];
const CITES = ["uses-data", "uses-method", "builds-on", "compares", "supports", "contradicts", "background"];
const HIGHLIGHTS = ["yellow", "green", "blue", "pink", "orange"];

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-10">
      <h2 className="caps mb-3">{title}</h2>
      {children}
    </section>
  );
}

function Swatch({ name }: { name: string }) {
  return (
    <div className="flex flex-col gap-1.5 text-xs text-ink-2">
      <div className="h-10 w-24 rounded-sm shadow-xs" style={{ backgroundColor: `var(--color-${name})` }} />
      {name}
    </div>
  );
}

function WindowedDemo() {
  const list = useWindowedList({ count: 452, rowHeight: 44 });
  return (
    <div className="h-64 overflow-y-auto rounded-lg bg-surface shadow-sm" data-testid="windowed-demo">
      <div role="list" aria-label="452 rows" {...list.listProps}>
        {list.rows.map(({ index }) => (
          <div
            role="listitem"
            key={index}
            {...list.getRowProps(index)}
            className="flex items-center justify-between border-b border-line px-4 text-sm outline-none focus-visible:bg-accent-soft"
          >
            <span className="font-serif text-[0.9375rem]">Row {index + 1} of 452</span>
            <TypeTag type={{ key: TOKEN_PAPER_TYPES[index % 7] ?? "method" }} />
          </div>
        ))}
      </div>
    </div>
  );
}

export function Gallery() {
  const { resolved } = useTheme();
  const [segment, setSegment] = useState<"all" | "background" | "uses_data" | "unresolved">("all");
  const [sheetOpen, setSheetOpen] = useState(false);
  return (
    <main className="mx-auto max-w-[1080px] px-6 py-8 sm:px-10">
      <h1 className="font-serif text-page font-semibold">Primitives</h1>
      <p className="mt-1 text-sm text-ink-2">
        Sprint 5 foundation on the Reading Room tokens · {resolved} theme · components/primitives/README.md
      </p>

      <Section title="Surfaces and ink">
        <div className="flex flex-wrap gap-3">
          {SURFACES.map((name) => (
            <Swatch key={name} name={name} />
          ))}
        </div>
        <div className="mt-4 flex flex-wrap gap-x-6 gap-y-2 rounded-lg bg-surface p-4 shadow-xs">
          {INKS.map((name) => (
            <span key={name} className="text-sm font-medium" style={{ color: `var(--color-${name})` }}>
              {name}
            </span>
          ))}
          <span className="text-sm text-muted-foreground">muted-foreground</span>
          <a className="text-sm text-primary underline underline-offset-2" href="#links">
            text-primary link
          </a>
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-2">
          {CITES.map((name) => (
            <span key={name} className="inline-flex items-center gap-1.5 text-xs text-ink-2">
              <span className="h-[3px] w-3 rounded-full" style={{ backgroundColor: `var(--color-cite-${name})` }} />
              {name}
            </span>
          ))}
          {HIGHLIGHTS.map((name) => (
            <span key={name} className="rounded-xs px-1.5 text-xs text-ink" style={{ backgroundColor: `var(--color-hl-${name})` }}>
              {name}
            </span>
          ))}
        </div>
      </Section>

      <Section title="Type">
        <div className="rounded-lg bg-surface p-6 shadow-sm">
          <div className="font-serif text-title font-semibold">BERT: Pre-training of Deep Bidirectional Transformers</div>
          <div className="mt-2 font-serif text-page font-semibold">All papers</div>
          <p className="mt-3 font-serif text-lead">
            The paper introduces BERT, a model that pre-trains deep bidirectional representations by jointly
            conditioning on both left and right context in all layers.
          </p>
          <p className="mt-3 font-serif text-reading">
            Summary prose, abstracts and review pages are set in the reading serif at 17/27.
          </p>
          <p className="mt-3 text-base">Interface base · rows, buttons, menus (15/22 sans)</p>
          <p className="text-sm text-ink-2">Meta line · authors · venue · year (13/18)</p>
          <p className="caps mt-2">Section label</p>
          <p className="mt-2 font-mono text-xs text-ink-2">devlin2019bert · arXiv 1810.04805 · DOI 10.18653/v1/n19-1423</p>
        </div>
      </Section>

      <Section title="shadcn/ui on the tokens (unedited components)">
        <div className="flex flex-wrap items-center gap-2">
          <Button>Read</Button>
          <Button variant="secondary">Secondary</Button>
          <Button variant="outline">Graph</Button>
          <Button variant="ghost">Ghost</Button>
          <Button variant="link">Link</Button>
          <Button variant="destructive">Delete</Button>
          <Button size="sm" variant="outline">
            Small
          </Button>
          <Button disabled>Disabled</Button>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Badge>Default</Badge>
          <Badge variant="secondary">Secondary</Badge>
          <Badge variant="outline">Outline</Badge>
          <Badge variant="destructive">Destructive</Badge>
          <Input className="max-w-64" placeholder="Filter this list" />
        </div>
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>Card title</CardTitle>
              <CardDescription>Card description in muted ink.</CardDescription>
            </CardHeader>
            <CardContent className="text-sm">Cards sit on the surface colour with the small elevation.</CardContent>
          </Card>
          <div className="flex flex-col gap-3">
            <Tabs defaultValue="references">
              <TabsList>
                <TabsTrigger value="references">References</TabsTrigger>
                <TabsTrigger value="cited">Cited by</TabsTrigger>
              </TabsList>
              <TabsContent value="references" className="text-sm text-ink-2">
                Tabs on the sunken track.
              </TabsContent>
            </Tabs>
            <Alert>
              <AlertTitle>Heads up</AlertTitle>
              <AlertDescription>Alerts use the card surface and muted ink.</AlertDescription>
            </Alert>
            <Alert variant="destructive">
              <AlertTitle>Processing failed</AlertTitle>
              <AlertDescription>GROBID timed out on page 14.</AlertDescription>
            </Alert>
          </div>
        </div>
      </Section>

      <Section title="Disclosure stack">
        <div className="max-w-(--width-column)">
          <DisclosureGroup label="Reading">
            <DisclosureRow
              id="summary"
              rememberScope="gallery"
              defaultOpen
              icon={<FileText />}
              title="Summary"
              preview="BERT pre-trains a deep bidirectional Transformer"
              count="8 fields · 3 contributions"
            >
              <p className="font-serif text-[1rem] leading-[1.5625rem]">
                Framing deep bidirectional pre-training as masked language modelling, so every layer conditions on
                both left and right context.
              </p>
            </DisclosureRow>
            <DisclosureRow
              id="abstract"
              rememberScope="gallery"
              icon={<FileText />}
              title="Abstract"
              serifPreview
              preview="We introduce a new language representation model called BERT, which stands for…"
            >
              <p className="font-serif">We introduce a new language representation model called BERT.</p>
            </DisclosureRow>
            <DisclosureRow
              id="references"
              rememberScope="gallery"
              icon={<Link2 />}
              title="References"
              preview="59 in library · 4 unresolved"
              count={63}
              stale="Citation types out of date"
            >
              <p className="text-sm">References list</p>
            </DisclosureRow>
            <DisclosureRow id="cited-by" rememberScope="gallery" icon={<Undo2 />} title="Cited by" preview="Papers in this library that cite it" count={49}>
              <p className="text-sm">Cited-by list</p>
            </DisclosureRow>
          </DisclosureGroup>
          <DisclosureGroup label="Yours">
            <DisclosureRow id="notes" rememberScope="gallery" icon={<NotebookPen />} title="Notes" serifPreview preview="“Revisit the ablations before citing the average gain.”">
              <p className="text-sm">Note editor</p>
            </DisclosureRow>
            <DisclosureRow id="annotations" rememberScope="gallery" icon={<Highlighter />} title="Annotations" preview="5 highlights, 2 notes · pages 1, 2 and 6" count={7}>
              <p className="text-sm">Annotations</p>
            </DisclosureRow>
          </DisclosureGroup>
        </div>
      </Section>

      <Section title="Filters and segments">
        <div className="flex flex-wrap items-center gap-2">
          <FilterPill label="Type">
            <p className="p-2 text-sm">Type picker</p>
          </FilterPill>
          <FilterPill label="Label">
            <p className="p-2 text-sm">Label picker</p>
          </FilterPill>
          <FilterPill label="Origin" value="Seeds" onClear={() => {}}>
            <p className="p-2 text-sm">Origin picker</p>
          </FilterPill>
          <FilterPill label="Year">
            <p className="p-2 text-sm">Year range</p>
          </FilterPill>
        </div>
        <div className="mt-4">
          <SegmentedControl
            aria-label="Citation type"
            value={segment}
            onValueChange={setSegment}
            options={[
              { value: "all", label: "All", count: 30 },
              { value: "background", label: "Background", count: 14 },
              { value: "uses_data", label: "Uses data", count: 4 },
              { value: "unresolved", label: "Unresolved", count: 9 },
            ]}
          />
        </div>
      </Section>

      <Section title="Tags and dots">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          {TOKEN_PAPER_TYPES.map((key) => (
            <TypeTag key={key} type={{ key }} />
          ))}
          <TypeTag type={null} />
          <TypeTag type={{ key: "method", name: "Method / tool / algorithm" }} stale />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-4 text-xs text-ink-2">
          <span className="inline-flex items-center gap-1.5">
            <StatusDot tone="amber" /> amber
          </span>
          <span className="inline-flex items-center gap-1.5">
            <StatusDot tone="accent" /> accent
          </span>
          <span className="inline-flex items-center gap-1.5">
            <StatusDot tone="danger" /> danger
          </span>
          <span className="inline-flex items-center gap-1.5">
            <StatusDot tone="muted" hollow /> hollow
          </span>
          <span className="inline-flex items-center gap-1.5">
            Analysis <StaleDot />
          </span>
          <PaperTypeBadge type={{ key: "method", name: "Method / tool / algorithm" }} />
          <LabelChips
            chips={[
              { label_id: "a", name: "Agent Harness", pool_id: "topics" },
              { label_id: "b", name: "Minimal Agent Harnesses", pool_id: "methods" },
              { label_id: "c", name: "Scaling Laws", pool_id: "topics" },
              { label_id: "d", name: "World Model", pool_id: "topics" },
            ]}
          />
        </div>
      </Section>

      <Section title="Skeletons">
        <div className="grid gap-8 md:grid-cols-2">
          <SkeletonPaperHeader />
          <div className="flex flex-col gap-6">
            <SkeletonList rows={3} />
            <SkeletonDisclosureGroup rows={3} />
          </div>
        </div>
      </Section>

      <Section title="Windowed list (452 rows, 44 px)">
        <WindowedDemo />
      </Section>

      <Section title="Sheet">
        <Button variant="outline" onClick={() => setSheetOpen(true)}>
          <BookOpen aria-hidden /> Open the floating sheet
        </Button>
        <SideSheet
          open={sheetOpen}
          onOpenChange={setSheetOpen}
          eyebrow={
            <>
              <TypeTag type={{ key: "method", name: "Method / tool / algorithm" }} className="text-sm" /> · 2019 · cited
              by 49 in library
            </>
          }
          title="BERT: Pre-training of Deep Bidirectional Transformers"
        >
          <div className="flex flex-col gap-3 px-[22px] pt-2 pb-5 text-sm">
            <p className="text-ink-2">J. Devlin, Ming-Wei Chang, Kenton Lee +3</p>
            <p className="font-serif text-[0.9375rem] leading-6">
              <Quote aria-hidden className="mr-1 inline size-3.5 text-ink-3" />
              BERT pre-trains deep bidirectional representations from unlabeled text.
            </p>
            <div className="flex gap-2">
              <Button size="sm">Read</Button>
              <Button size="sm" variant="outline">
                Open
              </Button>
            </div>
          </div>
        </SideSheet>
      </Section>
    </main>
  );
}
