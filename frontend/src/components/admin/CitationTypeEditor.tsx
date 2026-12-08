/**
 * Citation-type editor (admin taxonomy, design §4.3/§6.5(d)): name, description and the prompt
 * hint. Saving sends `PUT /admin/taxonomy/citation-types/{key}` (creates `version + 1`, active,
 * and marks dependent citation classifications stale); the version history with a diff sits
 * below the form.
 */

import { useState } from "react";
import { Save } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EditorCard, EditorField, EditorGroup, SaveBar, Tag } from "@/components/admin/editor-ui";
import { TextArea } from "@/components/admin/fields";
import { VersionHistory, type VersionEntry } from "@/components/admin/VersionHistory";
import { citationTypeVersionText } from "@/components/admin/version-text";
import {
  useActivateCitationType,
  useSaveCitationType,
  useTaxonomyVersions,
  type CitationTypeOut,
  type CitationTypeUpdate,
} from "@/components/admin/use-admin";

export function CitationTypeEditor({ citationType }: { citationType: CitationTypeOut }) {
  const save = useSaveCitationType(citationType.key);
  const activate = useActivateCitationType(citationType.key);
  const versions = useTaxonomyVersions("citation-types", citationType);

  const [name, setName] = useState(citationType.name);
  const [description, setDescription] = useState(citationType.description ?? "");
  const [promptHint, setPromptHint] = useState(citationType.prompt_hint ?? "");
  const [savedVersion, setSavedVersion] = useState<number | null>(null);

  // Re-sync when the selected version changes (e.g. after a save refetches the list).
  const [syncedVersion, setSyncedVersion] = useState(citationType.version);
  if (syncedVersion !== citationType.version) {
    setSyncedVersion(citationType.version);
    setName(citationType.name);
    setDescription(citationType.description ?? "");
    setPromptHint(citationType.prompt_hint ?? "");
  }

  const onSave = () => {
    const body: CitationTypeUpdate = { name, description, prompt_hint: promptHint };
    save.mutate(body, { onSuccess: (saved) => setSavedVersion(saved.version) });
  };

  const history: VersionEntry[] = versions.map((v) => ({
    version: v.version,
    active: v.version === citationType.version,
    createdAt: v.created_at,
    text: citationTypeVersionText(v),
  }));

  return (
    <>
      <EditorCard
        title={citationType.name}
        tags={
          <>
            <span className="font-mono text-xs text-ink-2">{citationType.key}</span>
            <Tag>v{citationType.version}</Tag>
            {citationType.active && <Tag tone="accent">active</Tag>}
          </>
        }
        description="Why a paper cites another. Saving creates a new version (activated immediately) and marks dependent citation classifications stale."
      >
        <EditorGroup label="Identity">
          <EditorField label="Name" htmlFor="ct-name">
            <Input id="ct-name" value={name} onChange={(e) => setName(e.target.value)} />
          </EditorField>
          <EditorField label="Description" htmlFor="ct-description">
            <TextArea
              id="ct-description"
              rows={3}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </EditorField>
        </EditorGroup>
        <EditorGroup label="Classifier">
          <EditorField
            label="Prompt hint"
            htmlFor="ct-hint"
            hint="Guidance for the citation classifier, e.g. which context sentences signal this type."
          >
            <TextArea
              id="ct-hint"
              rows={3}
              value={promptHint}
              onChange={(e) => setPromptHint(e.target.value)}
            />
          </EditorField>
        </EditorGroup>
        <SaveBar
          error={save.isError ? (save.error instanceof Error ? save.error.message : "Save failed.") : null}
          saved={
            savedVersion != null
              ? `Saved as version ${savedVersion} (now active); dependent outputs are marked stale.`
              : null
          }
        >
          <Button type="button" onClick={onSave} disabled={save.isPending}>
            <Save aria-hidden />
            {save.isPending ? "Saving…" : "Save (creates a new version)"}
          </Button>
        </SaveBar>
      </EditorCard>
      <VersionHistory
        versions={history}
        onActivate={(version) => activate.mutate(version)}
        activatePending={activate.isPending}
      />
    </>
  );
}
