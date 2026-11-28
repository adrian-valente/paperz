/**
 * Extract the Jinja2 template variables referenced by a prompt template (`{{ title }}`,
 * `{{ t.key }}`, ...). The admin API does not return a variable list, so the editor shows the
 * top-level names actually used in the `system`/`user` templates — that is what the renderer
 * will substitute (design §12).
 */
export function extractTemplateVariables(template: string): string[] {
  const names = new Set<string>();
  // Substitutions: {{ name }} / {{ name.attr }} — the top-level name is what the renderer gets.
  for (const match of template.matchAll(/\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)/g)) {
    const path = match[1];
    if (path != null) names.add(path.split(".")[0] ?? path);
  }
  // Loop sources: {% for x in collection %} — `collection` is also a template variable.
  for (const match of template.matchAll(/\{%\s*for\s+[A-Za-z_][A-Za-z0-9_]*\s+in\s+([A-Za-z_][A-Za-z0-9_]*)/g)) {
    const name = match[1];
    if (name != null) names.add(name);
  }
  return [...names].sort();
}
