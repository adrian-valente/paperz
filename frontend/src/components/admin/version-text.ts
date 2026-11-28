/**
 * Serializable text representation of a taxonomy/prompt version, used as the input of the
 * version-history diff (kept out of the editor components so they only export components).
 */

import type { CitationTypeOut, PaperTypeOut, PromptTemplateOut } from "@/components/admin/use-admin";

/** Paper-type version -> stable JSON text for the diff view. */
export function paperTypeVersionText(t: PaperTypeOut): string {
  return JSON.stringify(
    {
      name: t.name,
      description: t.description,
      summary_instructions: t.summary_instructions,
      summary_schema: t.summary_schema,
      secondary_fields: t.secondary_fields,
    },
    null,
    2,
  );
}

/** Citation-type version -> stable JSON text for the diff view. */
export function citationTypeVersionText(t: CitationTypeOut): string {
  return JSON.stringify(
    { name: t.name, description: t.description, prompt_hint: t.prompt_hint },
    null,
    2,
  );
}

/** Prompt version -> text for the diff view: system and user sections, clearly delimited. */
export function promptVersionText(t: PromptTemplateOut): string {
  return [`# system`, t.system, ``, `# user`, t.user].join("\n");
}
