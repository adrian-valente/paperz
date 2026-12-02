/**
 * Labels view (`/labels`, design §9.1/§9.5; R3 manual pools): pools → labels with paper counts,
 * creator, aliases and description; a client-side filter; the "recently created labels" feed
 * (LLM-created highlighted, with the paper that created them); and the create / rename / merge
 * dialogs. **Manual pools** (``auto_label = false``, e.g. the seeded “My labels”) are listed
 * first, with a “manual” badge — the LLM never touches them, only the user does. Empty state
 * when there are no pools yet (admins get a link to `/admin/labels`). SSE `label.created`
 * invalidates `["labels"]`, so new labels appear live.
 */

import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Plus, Sparkles, User } from "lucide-react";

import { CreateLabelDialog, MergeLabelDialog, RenameLabelDialog } from "@/components/labels/label-dialogs";
import {
  useLabelPools,
  usePoolLabels,
  useRecentLabels,
  type LabelOut,
  type LabelPoolOut,
} from "@/components/labels/use-labels";
import { ApiRequestError, type PaperDetail } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { queryKeys } from "@/lib/query-keys";

/** Lowercased haystack of a label for the filter box: name, aliases, description. */
function labelHaystack(label: LabelOut): string {
  return [label.name, ...(label.aliases ?? []), label.description ?? ""].join("\n").toLowerCase();
}

export function LabelsPage() {
  const pools = useLabelPools(false);
  const recent = useRecentLabels();
  const { data: user } = useSession();
  const [query, setQuery] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [renameFor, setRenameFor] = useState<LabelOut | null>(null);
  const [mergeFor, setMergeFor] = useState<LabelOut | null>(null);

  const needle = query.trim().toLowerCase();
  // R3: manual pools ("My labels" style — never labelled by the LLM) are listed first.
  const activePools = useMemo(
    () =>
      (pools.data ?? [])
        .filter((pool) => pool.archived_at == null)
        .sort((a, b) => Number(a.auto_label) - Number(b.auto_label) || a.name.localeCompare(b.name)),
    [pools.data],
  );
  const archivedPools = useMemo(
    () => (pools.data ?? []).filter((pool) => pool.archived_at != null),
    [pools.data],
  );

  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">Labels</h1>
          <p className="text-sm text-muted-foreground">
            Label pools and their labels. Every label has a live literature review page.
          </p>
        </div>
        <Button type="button" onClick={() => setCreateOpen(true)} disabled={activePools.length === 0}>
          <Plus aria-hidden /> Create label
        </Button>
      </header>

      <div className="flex flex-col gap-3 sm:max-w-sm">
        <Input
          aria-label="Filter labels"
          placeholder="Filter by name, alias or description…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>

      <RecentFeed query={recent} needle={needle} />

      {pools.isPending ? (
        <Skeleton className="h-40 w-full" />
      ) : pools.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {pools.error instanceof Error ? pools.error.message : "Could not load label pools."}
        </p>
      ) : activePools.length === 0 && archivedPools.length === 0 ? (
        <Card>
          <CardHeader>
            <CardTitle>No label pools yet</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2 text-sm text-muted-foreground">
            <p>
              paperz starts with no pools — create your first one (name, description, guidance, max
              labels per paper) and labelling starts with the next analyzed paper.
            </p>
            {user?.role === "admin" && (
              <p>
                <Link to="/admin/labels" className="text-primary underline underline-offset-2">
                  Create your first pool in the admin area
                </Link>
              </p>
            )}
          </CardContent>
        </Card>
      ) : (
        <>
          {activePools.map((pool) => (
            <PoolSection
              key={pool.id}
              pool={pool}
              needle={needle}
              onRename={setRenameFor}
              onMerge={setMergeFor}
            />
          ))}
          {archivedPools.map((pool) => (
            <PoolSection
              key={pool.id}
              pool={pool}
              needle={needle}
              onRename={setRenameFor}
              onMerge={setMergeFor}
            />
          ))}
        </>
      )}

      <CreateLabelDialog open={createOpen} onOpenChange={setCreateOpen} pools={pools.data ?? []} />
      {renameFor && (
        <RenameLabelDialog label={renameFor} open onOpenChange={(open) => !open && setRenameFor(null)} />
      )}
      {mergeFor && (
        <MergeLabelDialog label={mergeFor} open onOpenChange={(open) => !open && setMergeFor(null)} />
      )}
    </section>
  );
}

function PoolSection({
  pool,
  needle,
  onRename,
  onMerge,
}: {
  pool: LabelPoolOut;
  needle: string;
  onRename: (label: LabelOut) => void;
  onMerge: (label: LabelOut) => void;
}) {
  const labels = usePoolLabels(pool.id);
  const visible = useMemo(() => {
    const items = labels.data ?? [];
    const live = items.filter((label) => label.merged_into == null);
    if (needle === "") return live;
    return live.filter((label) => labelHaystack(label).includes(needle));
  }, [labels.data, needle]);

  return (
    <section aria-label={`Pool ${pool.name}`} className="flex flex-col gap-3">
      <header className="flex flex-wrap items-baseline gap-2">
        <h2 className="text-lg font-semibold">{pool.name}</h2>
        <Badge variant="secondary">
          {pool.label_count} label{pool.label_count === 1 ? "" : "s"}
        </Badge>
        <span className="text-xs text-muted-foreground">
          v{pool.version} · max {pool.max_labels_per_paper} labels per paper
        </span>
        {pool.archived_at != null && <Badge variant="outline">archived</Badge>}
        {!pool.auto_label && (
          <Badge
            variant="outline"
            title="Manual pool: the LLM never assigns or creates these labels — only you do"
          >
            manual
          </Badge>
        )}
      </header>
      {pool.description && <p className="text-sm text-muted-foreground">{pool.description}</p>}
      {labels.isPending ? (
        <Skeleton className="h-16 w-full" />
      ) : labels.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {labels.error instanceof Error ? labels.error.message : "Could not load the labels of this pool."}
        </p>
      ) : visible.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {needle === ""
            ? pool.auto_label
              ? "No labels yet — they appear as papers are labelled."
              : "No labels yet — add them from a paper's Labels section."
            : "No label matches the filter."}
        </p>
      ) : (
        <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
          {visible.map((label) => (
            <li key={label.id}>
              <LabelCard label={label} onRename={() => onRename(label)} onMerge={() => onMerge(label)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function LabelCard({
  label,
  onRename,
  onMerge,
}: {
  label: LabelOut;
  onRename: () => void;
  onMerge: () => void;
}) {
  return (
    <div className="flex h-full flex-col gap-1.5 rounded-md border border-border p-3">
      <div className="flex items-center gap-2">
        <Link
          to="/labels/$labelId"
          params={{ labelId: label.id }}
          className="font-medium text-primary hover:underline"
        >
          {label.name}
        </Link>
        <Badge variant={label.created_by === "llm" ? "default" : "secondary"} className="ml-auto">
          {label.created_by === "llm" ? "LLM" : "user"}
        </Badge>
      </div>
      <p className="text-xs text-muted-foreground">
        {label.paper_count} paper{label.paper_count === 1 ? "" : "s"}
        {label.aliases && label.aliases.length > 0 && <> · aliases: {label.aliases.join(", ")}</>}
      </p>
      {label.description && <p className="line-clamp-2 text-xs text-muted-foreground">{label.description}</p>}
      <div className="mt-auto flex gap-2 pt-1">
        <Button type="button" variant="outline" size="xs" onClick={onRename}>
          Rename
        </Button>
        <Button type="button" variant="outline" size="xs" onClick={onMerge}>
          Merge…
        </Button>
      </div>
    </div>
  );
}

/** The "recently created labels" feed (design §6.5c); LLM-created labels are highlighted. */
function RecentFeed({
  query,
  needle,
}: {
  query: ReturnType<typeof useRecentLabels>;
  needle: string;
}) {
  const items = useMemo(
    () => query.data?.pages.flatMap((page) => page.items) ?? [],
    [query.data],
  );
  const visible = needle === "" ? items : items.filter((label) => labelHaystack(label).includes(needle));
  if (query.isPending) return <Skeleton className="h-24 w-full" />;
  if (query.isError || visible.length === 0) return null;
  return (
    <section aria-label="Recently created labels" className="flex flex-col gap-2">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
        Recently created
      </h2>
      <ul className="flex flex-col gap-1">
        {visible.map((label) => (
          <RecentLabelItem key={label.id} label={label} />
        ))}
      </ul>
    </section>
  );
}

/** The paper that created an LLM label, for the recent feed ("created while labelling …"). */
function useCreatingPaper(paperId: string | null) {
  return useQuery({
    queryKey: queryKeys.papers.detail(paperId ?? "none"),
    enabled: paperId != null,
    queryFn: async (): Promise<PaperDetail> => {
      const { data, error, response } = await api.GET("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: paperId as string } },
      });
      if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
      return data;
    },
  });
}

function RecentLabelItem({ label }: { label: LabelOut }) {
  const creatingPaper = useCreatingPaper(label.created_from_paper_id ?? null);
  const paper = label.created_from_paper_id != null ? (creatingPaper.data ?? null) : null;
  return (
    <li className="flex flex-wrap items-center gap-2 rounded-md border border-border px-3 py-2 text-sm">
      {label.created_by === "llm" ? (
        <Badge>
          <Sparkles aria-hidden className="size-3" /> LLM
        </Badge>
      ) : (
        <Badge variant="secondary">
          <User aria-hidden className="size-3" /> user
        </Badge>
      )}
      <Link to="/labels/$labelId" params={{ labelId: label.id }} className="font-medium hover:underline">
        {label.name}
      </Link>
      <span className="text-xs text-muted-foreground">{formatDateTime(label.created_at)}</span>
      {label.created_from_paper_id != null && (
        <Link
          to="/papers/$paperId"
          params={{ paperId: label.created_from_paper_id }}
          className="text-xs text-primary underline underline-offset-2"
          title={paper?.title ?? undefined}
        >
          created while labelling {paper?.title ?? "a paper"}
        </Link>
      )}
    </li>
  );
}
