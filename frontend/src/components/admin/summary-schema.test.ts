import { describe, expect, it } from "vitest";

import {
  fieldProblems,
  fieldsToSchema,
  jsonSchemaToFieldType,
  schemaToFields,
  validateFields,
} from "@/components/admin/summary-schema";

describe("schemaToFields", () => {
  it("maps the stored JSON schema to ordered field defs with the right types", () => {
    const schema = {
      type: "object",
      additionalProperties: false,
      properties: {
        problem: { type: "string", title: "Problem", description: "The problem." },
        results: { type: "array", items: { type: "string" }, title: "Results" },
        sample_size: { type: "number", title: "n" },
        flag: { type: "boolean" },
        weird: { type: "object" },
      },
      required: ["problem"],
    };
    expect(schemaToFields(schema)).toEqual([
      { name: "problem", description: "The problem.", type: "text" },
      { name: "results", description: "", type: "list" },
      { name: "sample_size", description: "", type: "number" },
      { name: "flag", description: "", type: "boolean" },
      { name: "weird", description: "", type: "text" },
    ]);
  });

  it("returns an empty list for missing or property-less schemas", () => {
    expect(schemaToFields(null)).toEqual([]);
    expect(schemaToFields(undefined)).toEqual([]);
    expect(schemaToFields({ type: "object" })).toEqual([]);
  });
});

describe("jsonSchemaToFieldType", () => {
  it("treats integer as number", () => {
    expect(jsonSchemaToFieldType({ type: "integer" })).toBe("number");
  });
});

describe("fieldsToSchema", () => {
  it("round-trips fields through the schema and back", () => {
    const fields = [
      { name: "problem", description: "The problem.", type: "text" as const },
      { name: "results", description: "", type: "list" as const },
      { name: "n", description: "", type: "number" as const },
      { name: "flag", description: "", type: "boolean" as const },
    ];
    const schema = fieldsToSchema(fields);
    expect(schema).toMatchObject({
      type: "object",
      additionalProperties: false,
      required: ["problem", "results", "n", "flag"],
      properties: {
        problem: { type: "string" },
        results: { type: "array", items: { type: "string" } },
        n: { type: "number" },
        flag: { type: "boolean" },
      },
    });
    expect(schemaToFields(schema)).toEqual(fields);
  });

  it("keeps the previous display title for unchanged keys and uses the name for new keys", () => {
    const previous = {
      type: "object",
      properties: { problem: { type: "string", title: "Problem statement" } },
      required: ["problem"],
    };
    const schema = fieldsToSchema(
      [
        { name: "problem", description: "", type: "text" },
        { name: "key_idea", description: "", type: "text" },
      ],
      previous,
    );
    const properties = schema.properties as Record<string, Record<string, unknown>>;
    expect(properties.problem?.title).toBe("Problem statement");
    expect(properties.key_idea?.title).toBe("key_idea");
  });
});

describe("validateFields", () => {
  it("accepts a valid list", () => {
    expect(
      validateFields([
        { name: "problem", description: "", type: "text" },
        { name: "key_idea", description: "", type: "list" },
      ]),
    ).toEqual([]);
  });

  it("rejects empty, malformed and duplicate names", () => {
    const errors = validateFields([
      { name: "", description: "", type: "text" },
      { name: "Bad Name", description: "", type: "text" },
      { name: "ok", description: "", type: "text" },
      { name: "ok", description: "", type: "number" },
    ]);
    expect(errors).toHaveLength(3);
    expect(errors.join("\n")).toMatch(/name is empty/);
    expect(errors.join("\n")).toMatch(/must match/);
    expect(errors.join("\n")).toMatch(/duplicate name "ok"/);
  });
});

describe("fieldProblems", () => {
  it("points each problem at its field (the editor shows it under that field)", () => {
    expect(
      fieldProblems([
        { name: "ok", description: "", type: "text" },
        { name: "Bad Name", description: "", type: "text" },
        { name: "ok", description: "", type: "number" },
      ]),
    ).toEqual([
      { index: 1, message: 'name "Bad Name" must match /^[a-z][a-z0-9_]*$/' },
      { index: 2, message: 'duplicate name "ok"' },
    ]);
  });
});
