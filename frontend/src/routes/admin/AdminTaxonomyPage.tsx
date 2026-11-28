/**
 * Admin: paper types and citation types, with versions (design §4.3–§4.4, §9.1). T25.
 *
 * Two tabs (paper types / citation types); each lists the active version of every key and shows
 * the editor for the selected one. Saving creates a new version; the history view diffs versions
 * and can activate an older one. Non-admins see the "not allowed" panel (the API answers 403).
 */

import { useState } from "react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { CitationTypeEditor } from "@/components/admin/CitationTypeEditor";
import { PaperTypeEditor } from "@/components/admin/PaperTypeEditor";
import { useCitationTypes, usePaperTypes, useSeedTaxonomyVersions } from "@/components/admin/use-admin";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

export function AdminTaxonomyPage() {
  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Taxonomy</h1>
        <p className="text-sm text-muted-foreground">
          Paper types (with their summary schemas) and citation types. Every save creates a new
          version and marks dependent outputs stale.
        </p>
      </header>
      <AdminGate>
        <Tabs defaultValue="paper-types">
          <TabsList>
            <TabsTrigger value="paper-types">Paper types</TabsTrigger>
            <TabsTrigger value="citation-types">Citation types</TabsTrigger>
          </TabsList>
          <TabsContent value="paper-types" className="mt-4">
            <PaperTypesAdmin />
          </TabsContent>
          <TabsContent value="citation-types" className="mt-4">
            <CitationTypesAdmin />
          </TabsContent>
        </Tabs>
      </AdminGate>
    </section>
  );
}

function PaperTypesAdmin() {
  const query = usePaperTypes();
  useSeedTaxonomyVersions("paper-types", query.data);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  if (query.isError) return <AdminQueryError error={query.error} />;
  const items = query.data ?? [];
  const selected = items.find((i) => i.key === selectedKey) ?? items[0];

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
      {items.length === 0 && query.isPending ? (
        <p className="text-sm text-muted-foreground">Loading paper types…</p>
      ) : (
        <ul aria-label="Paper types" className="flex flex-col gap-1">
          {items.map((t) => (
            <li key={t.key}>
              <button
                type="button"
                onClick={() => setSelectedKey(t.key)}
                aria-current={selected?.key === t.key}
                className={cn(
                  "flex w-full flex-col items-start gap-0.5 rounded-md border px-3 py-2 text-left text-sm hover:bg-accent",
                  selected?.key === t.key ? "border-foreground bg-accent" : "border-border",
                )}
              >
                <span className="font-medium">{t.name}</span>
                <span className="flex items-center gap-2 text-xs text-muted-foreground">
                  <span className="font-mono">{t.key}</span>
                  <span>v{t.version}</span>
                  {t.active && <Badge variant="secondary">active</Badge>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {selected && <PaperTypeEditor key={selected.key} paperType={selected} />}
    </div>
  );
}

function CitationTypesAdmin() {
  const query = useCitationTypes();
  useSeedTaxonomyVersions("citation-types", query.data);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  if (query.isError) return <AdminQueryError error={query.error} />;
  const items = query.data ?? [];
  const selected = items.find((i) => i.key === selectedKey) ?? items[0];

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
      {items.length === 0 && query.isPending ? (
        <p className="text-sm text-muted-foreground">Loading citation types…</p>
      ) : (
        <ul aria-label="Citation types" className="flex flex-col gap-1">
          {items.map((t) => (
            <li key={t.key}>
              <button
                type="button"
                onClick={() => setSelectedKey(t.key)}
                aria-current={selected?.key === t.key}
                className={cn(
                  "flex w-full flex-col items-start gap-0.5 rounded-md border px-3 py-2 text-left text-sm hover:bg-accent",
                  selected?.key === t.key ? "border-foreground bg-accent" : "border-border",
                )}
              >
                <span className="font-medium">{t.name}</span>
                <span className="flex items-center gap-2 text-xs text-muted-foreground">
                  <span className="font-mono">{t.key}</span>
                  <span>v{t.version}</span>
                  {t.active && <Badge variant="secondary">active</Badge>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {selected && <CitationTypeEditor key={selected.key} citationType={selected} />}
    </div>
  );
}
