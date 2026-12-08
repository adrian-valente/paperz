/**
 * Conversion between a paper type's `summary_schema` (a JSON schema object, as stored in
 * `paper_types.summary_schema` and returned by the admin API) and the ordered field list the
 * admin UI edits (design §4.4 / §6.5: name, description, type).
 *
 * The stored shape (see the T19 stubs) is:
 *   { type: "object", additionalProperties: false,
 *     properties: { <key>: { type, title?, description? } }, required: [<key>...] }
 *
 * Field types offered by the editor (always nullable — the LLM answers `null` when the paper
 * does not report a field):
 *   text        -> { type: "string" }
 *   list of text-> { type: "array", items: { type: "string" } }
 *   number      -> { type: "number" }
 *   boolean     -> { type: "boolean" }
 */

export type SummaryFieldType = "text" | "list" | "number" | "boolean";

export interface SummaryFieldDef {
  /** JSON-schema property key, e.g. `key_idea`. */
  name: string;
  description: string;
  type: SummaryFieldType;
}

export const SUMMARY_FIELD_TYPES: { value: SummaryFieldType; label: string }[] = [
  { value: "text", label: "text" },
  { value: "list", label: "list of text" },
  { value: "number", label: "number" },
  { value: "boolean", label: "boolean" },
];

/** Property keys must stay valid, stable JSON-schema keys (the stubs use snake_case). */
export const FIELD_NAME_PATTERN = /^[a-z][a-z0-9_]*$/;

type JsonSchema = Record<string, unknown>;

function asRecord(value: unknown): JsonSchema | null {
  return value != null && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonSchema)
    : null;
}

/** Map a stored JSON-schema property to the editor's field type; unknown shapes become `text`. */
export function jsonSchemaToFieldType(prop: unknown): SummaryFieldType {
  const p = asRecord(prop);
  const type = p?.type;
  if (type === "boolean") return "boolean";
  if (type === "number" || type === "integer") return "number";
  if (type === "array") {
    const items = asRecord(p?.items);
    if (items?.type === "string" || items == null) return "list";
  }
  return "text";
}

/** Editor field type -> stored JSON-schema property. */
export function fieldTypeToJsonSchema(type: SummaryFieldType): JsonSchema {
  switch (type) {
    case "list":
      return { type: "array", items: { type: "string" } };
    case "number":
      return { type: "number" };
    case "boolean":
      return { type: "boolean" };
    case "text":
      return { type: "string" };
  }
}

/** `summary_schema` -> ordered field list (property insertion order is preserved by JSON). */
export function schemaToFields(schema: JsonSchema | null | undefined): SummaryFieldDef[] {
  const properties = asRecord(schema?.properties);
  if (properties == null) return [];
  return Object.entries(properties).map(([name, prop]) => {
    const p = asRecord(prop) ?? {};
    return {
      name,
      description: typeof p.description === "string" ? p.description : "",
      type: jsonSchemaToFieldType(prop),
    };
  });
}

/**
 * Ordered field list -> `summary_schema` to store. `previous` (the schema being edited) keeps
 * the display `title` of unchanged keys, so saving without renaming does not demote labels to
 * raw keys; new keys get `title = name`.
 */
export function fieldsToSchema(
  fields: SummaryFieldDef[],
  previous?: JsonSchema | null,
): JsonSchema {
  const previousProperties = asRecord(previous?.properties) ?? {};
  const properties: Record<string, JsonSchema> = {};
  for (const field of fields) {
    const old = asRecord(previousProperties[field.name]);
    const title = typeof old?.title === "string" ? old.title : field.name;
    properties[field.name] = { ...fieldTypeToJsonSchema(field.type), title, description: field.description };
  }
  return {
    type: "object",
    additionalProperties: false,
    properties,
    required: fields.map((f) => f.name),
  };
}

/** One problem of the field list: the field's position and what is wrong with it. */
export interface FieldProblem {
  index: number;
  message: string;
}

/** The problems of the field list, at most one per field (shown under that field); empty when valid. */
export function fieldProblems(fields: SummaryFieldDef[]): FieldProblem[] {
  const problems: FieldProblem[] = [];
  const seen = new Set<string>();
  fields.forEach((field, index) => {
    if (field.name.trim() === "") {
      problems.push({ index, message: "name is empty" });
    } else if (!FIELD_NAME_PATTERN.test(field.name)) {
      problems.push({ index, message: `name "${field.name}" must match ${FIELD_NAME_PATTERN}` });
    } else if (seen.has(field.name)) {
      problems.push({ index, message: `duplicate name "${field.name}"` });
    }
    seen.add(field.name);
  });
  return problems;
}

/** Validation errors for the field list as sentences ("field #2: name is empty"); empty when valid. */
export function validateFields(fields: SummaryFieldDef[]): string[] {
  return fieldProblems(fields).map((problem) => `field #${problem.index + 1}: ${problem.message}`);
}
