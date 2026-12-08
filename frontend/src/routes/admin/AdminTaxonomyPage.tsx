/**
 * Admin: paper types and citation types, with versions (design §4.3–§4.4, §9.1). T25; sprint 5
 * restyle (admin page frame, master–detail editor, history card).
 *
 * Two tabs (paper types / citation types); each lists the active version of every key and shows
 * the editor for the selected one. Saving creates a new version; the history view diffs versions
 * and can activate an older one. Non-admins see the "not allowed" panel (the API answers 403).
 */

import { useState } from "react";

import { AdminGate, AdminQueryError } from "@/components/admin/AdminGate";
import { AdminPageFrame } from "@/components/admin/AdminPage";
import { CitationTypeEditor } from "@/components/admin/CitationTypeEditor";
import { EditorLayout, EditorList } from "@/components/admin/editor-ui";
import { PaperTypeEditor } from "@/components/admin/PaperTypeEditor";
import { useCitationTypes, usePaperTypes, useSeedTaxonomyVersions } from "@/components/admin/use-admin";
import { paperTypeTokenColor } from "@/components/primitives/paper-type-tokens";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { citationTypeCssColor } from "@/graph/graph-palette";

const TAB_LIST = "rounded-sm p-0.5 group-data-[orientation=horizontal]/tabs:h-8";
const TAB_TRIGGER =
  "rounded-[6px] px-3 text-[0.78125rem] data-[state=active]:font-[560] dark:data-[state=active]:border-transparent dark:data-[state=active]:bg-surface data-[state=active]:bg-surface";

function ListSkeleton({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} className="flex flex-col gap-1 motion-safe:animate-pulse">
      {[0, 1, 2, 3, 4].map((index) => (
        <div key={index} className="h-9 rounded-sm bg-surface-2" />
      ))}
    </div>
  );
}

export function AdminTaxonomyPage() {
  return (
    <AdminPageFrame
      wide
      title="Taxonomy"
      description="Paper types (with their summary schemas) and citation types. Every save creates a new version and marks dependent outputs stale."
    >
      <AdminGate>
        <Tabs defaultValue="paper-types" className="gap-5">
          <TabsList className={TAB_LIST}>
            <TabsTrigger value="paper-types" className={TAB_TRIGGER}>
              Paper types
            </TabsTrigger>
            <TabsTrigger value="citation-types" className={TAB_TRIGGER}>
              Citation types
            </TabsTrigger>
          </TabsList>
          <TabsContent value="paper-types">
            <PaperTypesAdmin />
          </TabsContent>
          <TabsContent value="citation-types">
            <CitationTypesAdmin />
          </TabsContent>
        </Tabs>
      </AdminGate>
    </AdminPageFrame>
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
    <EditorLayout
      list={
        items.length === 0 && query.isPending ? (
          <ListSkeleton label="Loading paper types" />
        ) : (
          <EditorList
            label="Paper types"
            selectedId={selected?.key}
            onSelect={setSelectedKey}
            items={items.map((t) => ({ id: t.key, title: t.name, meta: `v${t.version}`, color: paperTypeTokenColor(t.key) }))}
          />
        )
      }
    >
      {selected && <PaperTypeEditor key={selected.key} paperType={selected} />}
    </EditorLayout>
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
    <EditorLayout
      list={
        items.length === 0 && query.isPending ? (
          <ListSkeleton label="Loading citation types" />
        ) : (
          <EditorList
            label="Citation types"
            selectedId={selected?.key}
            onSelect={setSelectedKey}
            items={items.map((t) => ({ id: t.key, title: t.name, meta: `v${t.version}`, color: citationTypeCssColor(t.key) }))}
          />
        )
      }
    >
      {selected && <CitationTypeEditor key={selected.key} citationType={selected} />}
    </EditorLayout>
  );
}
